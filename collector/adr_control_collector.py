#!/usr/bin/env python3
"""ADR control-plane collector (thesis Mechanism B feature source).

Tails ChirpStack v4's per-device Redis frame-log streams (device:{devEUI}:stream:frame),
where FOpts/FRMPayload are logged DECRYPTED (plaintext_f_opts=True).

Writes THREE measurements to InfluxDB bucket 'lorawan-metrics' (org thesis-research),
all tagged dev_eui; join to network_stats on dev_eui downstream.

  adr_control   SPARSE. One point per LinkADR MAC command. Unchanged semantics --
                cmd=LinkADRReq / LinkADRAns, status bits preserved separately
                (Feature Specification section 3). Existing queries are unaffected.

  adr_uplink    DENSE, one point per data uplink. Added 2026-08-29 (DEC-026 / DEC-027).
                Carries the ADRACKReq bit, which lived ONLY in the raw FCtrl byte and
                was therefore lost when the Redis stream aged out at 10 frames/device.
                Run 002's keepalive events at f_cnt_up 67 and 132 were unrecoverable
                for exactly this reason.

  adr_downlink  One point per downlink, INCLUDING when it carries no MAC commands.
                This is the DEC-027 sustained-regime discriminant: at the ADRACKReq
                event a benign node's answer carries LinkADRReq (fopts_len=10,
                mac_count=2) and Mechanism B's answer is bare (fopts_len=0,
                mac_count=0). linkadr_points() emits nothing for the bare case, so in
                InfluxDB it was indistinguishable from no event having occurred --
                the Hygiene rule 4 absence-as-no-information failure.

ADRACKReq lives in uplink FCtrl bit 6 (0x40); it is RFU on the downlink and is not
recorded there.

RADIO AND TIMESTAMP FIELDS (DEC-040, 2026-08-30). tx_info.frequency,
rx_info[0].channel, the LoRa modulation parameters and rx_info[0].ns_time were ALL
already inside the parsed protobuf and were discarded -- only phy_payload was read.
The consequence was that section 2.2's "transmission frequency" and "channel occupancy"
features had NO DATA SOURCE ANYWHERE, the section 3.7.1 channel-histogram baseline check
was unrunnable, and every point was stamped at INGEST time rather than at gateway
reception as DEC-004 requires. The Redis frame stream caps at 10 frames per device, so
none of it was recoverable retroactively.

  --dryrun N   parse last N entries of every stream, print, NO InfluxDB write
  --selftest   decode known frames, assert expected shape, exit. No Redis, no Influx.
  (default)    live-tail all streams and write all three measurements
"""
import os, sys, time, json, argparse, subprocess
import redis
from chirpstack_api.stream import frame_pb2
from influxdb_client import InfluxDBClient, Point, WritePrecision
from influxdb_client.client.write_api import SYNCHRONOUS

INFLUX_URL="http://localhost:8086"; INFLUX_ORG="thesis-research"; INFLUX_BUCKET="lorawan-metrics"
TOKEN_FILE=os.environ.get("INFLUX_TOKEN_FILE", os.path.expanduser("~/.influxdb_token"))
REDIS_CANDIDATES=["172.19.0.3","127.0.0.1"]
STREAM_MATCH="device:*:stream:frame"

DOWN={0x02:2,0x03:4,0x04:1,0x05:4,0x06:0,0x07:5,0x08:1,0x09:1,0x0A:4,0x0B:1,0x0C:1,0x0D:5,0x0E:2,0x0F:1}
UP  ={0x02:0,0x03:1,0x04:0,0x05:1,0x06:2,0x07:1,0x08:0,0x09:0,0x0A:1,0x0B:1,0x0C:0,0x0D:0,0x0F:1}
NAME={0x02:'LinkCheck',0x03:'LinkADR',0x04:'DutyCycle',0x05:'RXParamSetup',0x06:'DevStatus',0x07:'NewChannel',0x08:'RXTimingSetup',0x09:'TxParamSetup',0x0A:'DlChannel',0x0B:'Rekey',0x0C:'ADRParamSetup',0x0D:'DeviceTime',0x0E:'ForceRejoin',0x0F:'RejoinParamSetup'}

def resolve_redis():
    cands=list(REDIS_CANDIDATES)
    try:
        j=json.loads(subprocess.check_output(["docker","inspect","chirpstack-docker-redis-1"],text=True,timeout=5))
        for n in j[0]["NetworkSettings"]["Networks"].values():
            ip=n.get("IPAddress")
            if ip and ip not in cands: cands.insert(0,ip)
    except Exception: pass
    for h in cands:
        try:
            r=redis.Redis(host=h,port=6379,socket_connect_timeout=2); r.ping(); return r,h
        except Exception: pass
    raise SystemExit("cannot reach ChirpStack redis on any of %s"%cands)

def walk_macs(buf,down):
    tab=DOWN if down else UP; i=0; out=[]
    while i<len(buf):
        cid=buf[i]; i+=1; ln=tab.get(cid)
        if ln is None: break
        out.append((cid,buf[i:i+ln])); i+=ln
    return out

def is_data(phy):
    return len(phy)>=8 and (phy[0]>>5) in (2,3,4,5)

def mac_commands(phy,down):
    if not is_data(phy): return []
    fol=phy[5]&0x0F
    rest=phy[8+fol:]
    fport=rest[0] if len(rest)>4 else None
    if fol>0:      src=phy[8:8+fol]
    elif fport==0: src=rest[1:-4]
    else:          return []
    return walk_macs(src,down)

def fcnt(phy): return phy[6]|phy[7]<<8
def eui_of(key): return key.split("{")[1].split("}")[0]

def shape(phy,down):
    """Decode FCtrl and frame shape. Returns None for non-data frames (joins)."""
    if not is_data(phy): return None
    f=phy[5]; fol=f&0x0F
    rest=phy[8+fol:]
    macs=mac_commands(phy,down)
    return dict(mtype=phy[0]>>5, fcnt=fcnt(phy), adr=(f>>7)&1, ack=(f>>5)&1,
                adr_ack_req=0 if down else (f>>6)&1,
                fpending=((f>>4)&1) if down else 0,
                fopts_len=fol, mac_count=len(macs),
                linkadr_count=sum(1 for c,_ in macs if c==0x03),
                fport=(rest[0] if len(rest)>4 else -1), phy_len=len(phy))

def radio_of(m,down):
    """Radio and reception metadata, from fields already present in the frame log.

    ts_src records WHERE the timestamp came from. A SILENT fallback would be the
    absence-as-no-information failure again: rows stamped from different clocks would be
    indistinguishable from each other.
      0 = rx_info[0].ns_time -- gateway reception. What DEC-004 specifies.
      1 = frame-log time     -- network server, measured ~210 ms later than ns_time.
      2 = neither available  -- ts_ns is None and InfluxDB stamps at ingest.
    A downlink has no rx_info, so it has no channel (-1) and always uses ts_src=1.
    """
    d={"freq_hz":0,"channel":-1,"sf":0,"bw_hz":0,"ts_ns":None,"ts_src":2}
    try:
        d["freq_hz"]=int(m.tx_info.frequency)
        lo=m.tx_info.modulation.lora
        d["sf"]=int(lo.spreading_factor); d["bw_hz"]=int(lo.bandwidth)
    except Exception: pass
    if not down:
        try:
            rx=m.rx_info[0]
            d["channel"]=int(rx.channel)
            if rx.ns_time.seconds:
                d["ts_ns"]=rx.ns_time.seconds*1000000000+rx.ns_time.nanos
                d["ts_src"]=0
        except Exception: pass
    if d["ts_ns"] is None:
        try:
            if m.time.seconds:
                d["ts_ns"]=m.time.seconds*1000000000+m.time.nanos
                d["ts_src"]=1
        except Exception: pass
    return d

def shape_point(phy,down,eui,radio=None):
    s=shape(phy,down)
    if s is None: return None
    p=(Point("adr_downlink" if down else "adr_uplink").tag("dev_eui",eui)
       .field("fcnt",int(s["fcnt"])).field("mtype",int(s["mtype"]))
       .field("adr",int(s["adr"])).field("ack",int(s["ack"]))
       .field("fopts_len",int(s["fopts_len"])).field("mac_count",int(s["mac_count"]))
       .field("linkadr_count",int(s["linkadr_count"]))
       .field("fport",int(s["fport"])).field("phy_len",int(s["phy_len"])))
    if down: p=p.field("fpending",int(s["fpending"]))
    else:    p=p.field("adr_ack_req",int(s["adr_ack_req"]))
    if radio is not None:
        p=(p.field("freq_hz",int(radio["freq_hz"])).field("channel",int(radio["channel"]))
            .field("sf",int(radio["sf"])).field("bw_hz",int(radio["bw_hz"]))
            .field("ts_src",int(radio["ts_src"])))
        if radio["ts_ns"] is not None:
            p=p.time(radio["ts_ns"],WritePrecision.NS)
    return p

def linkadr_points(phy,down,eui,radio=None):
    pts=[]
    for cid,args in mac_commands(phy,down):
        if cid!=0x03: continue
        if down and len(args)>=4:
            pts.append(Point("adr_control").tag("dev_eui",eui).tag("cmd","LinkADRReq")
                .field("commanded_dr",int(args[0]>>4)).field("commanded_txpower",int(args[0]&0x0F))
                .field("chmask",int(args[1]|args[2]<<8)).field("nbtrans",int(args[3]&0x0F))
                .field("fcnt",int(fcnt(phy))))
        elif (not down) and len(args)>=1:
            st=args[0]
            pts.append(Point("adr_control").tag("dev_eui",eui).tag("cmd","LinkADRAns")
                .field("status",int(st)).field("chmask_ack",int(st&1)).field("datarate_ack",int((st>>1)&1))
                .field("power_ack",int((st>>2)&1)).field("nack",int(0 if (st&7)==7 else 1))
                .field("fcnt",int(fcnt(phy))))
    # DEC-040. Stamped from the same source as the shape point so a frame's rows never
    # straddle two clocks. This does NOT fix the DEC-036 collapse: two LinkADRReq in one
    # downlink come from ONE frame and therefore share one timestamp, so the second still
    # overwrites the first. linkadr_exchange_count is summed from
    # adr_downlink.linkadr_count for that reason and remains so.
    if radio is not None and radio["ts_ns"] is not None:
        pts=[p.time(radio["ts_ns"],WritePrecision.NS) for p in pts]
    return pts

def selftest():
    """Deterministic parser check against CAPTURED frames.

    Frames 1, 2 and 5 are real PHY payloads pulled from the ChirpStack Redis frame
    log on 2026-08-29 and pinned here BEFORE the 10-frame cap aged them out. Frames
    3 and 4 are synthesised uplinks (an uplink PHY with the ADRACKReq bit set was no
    longer in the stream by capture time; frame 2's answering uplink at f_cnt_up 134
    carried it, and is recorded in the Run 002 note).

    Frame 5 is the CONFOUNDER and the reason this test exists: T1000A-Node1 still
    sends ConfirmedDataUp (DEC-005, never fixed), so ChirpStack returns a bare 12-byte
    ACK downlink that is shape-identical to the Mechanism B keepalive answer in every
    field except FCtrl bit 5. fopts_len and mac_count alone DO NOT separate them."""
    fails=[]
    def chk(name,got,exp):
        ok = got==exp
        print("  %-28s %-18s %s"%(name,repr(got),"ok" if ok else "EXPECTED %r"%(exp,)))
        if not ok: fails.append(name)

    print("frame 1: CAPTURED attack keepalive answer (Run 002 ep1)")
    s=shape(bytes.fromhex("6037570401800200ee3f3c34"),True)
    chk("mtype",s["mtype"],3); chk("phy_len",s["phy_len"],12); chk("fcnt",s["fcnt"],2)
    chk("adr",s["adr"],1); chk("fopts_len",s["fopts_len"],0)
    chk("mac_count",s["mac_count"],0); chk("linkadr_count",s["linkadr_count"],0)
    chk("fport",s["fport"],-1)

    print("frame 2: CAPTURED honest keepalive answer (Run 002 ep2, DevAddr 010157AC)")
    phy=bytes.fromhex("60ac5701018a05000300020070033a00ff01404d4e30")
    s=shape(phy,True)
    chk("phy_len",s["phy_len"],22); chk("adr",s["adr"],1); chk("ack",s["ack"],0)
    chk("fcnt",s["fcnt"],5)
    chk("fopts_len",s["fopts_len"],10)
    chk("mac_count",s["mac_count"],2); chk("linkadr_count",s["linkadr_count"],2)
    m=mac_commands(phy,True)
    chk("last LinkADRReq dr",m[-1][1][0]>>4,3)
    chk("last LinkADRReq txp",m[-1][1][0]&0x0F,10)

    print("frame 3: SYNTHESISED uplink with ADRACKReq set")
    up=bytes.fromhex("40"+"ac570101"+"c0"+"4300"+"02"+"0011223344556677"+"deadbeef")
    s=shape(up,False)
    chk("adr",s["adr"],1); chk("adr_ack_req",s["adr_ack_req"],1)
    chk("fcnt",s["fcnt"],67); chk("fopts_len",s["fopts_len"],0); chk("fport",s["fport"],2)

    print("frame 4: SYNTHESISED uplink, ADR set, ADRACKReq clear")
    up=bytes.fromhex("40"+"ac570101"+"80"+"0100"+"02"+"0011223344556677"+"deadbeef")
    s=shape(up,False)
    chk("adr",s["adr"],1); chk("adr_ack_req",s["adr_ack_req"],0)

    print("frame 5: CAPTURED T1000A-Node1 bare ACK downlink -- THE CONFOUNDER")
    phy=bytes.fromhex("604623b501a05b2ee5dd120e")
    s=shape(phy,True)
    chk("phy_len",s["phy_len"],12); chk("fopts_len",s["fopts_len"],0)
    chk("mac_count",s["mac_count"],0)
    chk("ack (SEPARATES it)",s["ack"],1)
    print("    NOTE: identical to frame 1 on fopts_len/mac_count/phy_len. The DEC-027")
    print("    discriminant MUST be conditioned on ack==0 AND on the answered uplink")
    print("    carrying adr_ack_req==1, or every confirmed uplink is a false positive.")

    print("frame 6: SYNTHESISED uplink frame log -- radio fields + ns_time (DEC-040)")
    fl=frame_pb2.UplinkFrameLog()
    fl.tx_info.frequency=904500000
    fl.tx_info.modulation.lora.spreading_factor=7
    fl.tx_info.modulation.lora.bandwidth=125000
    rx=fl.rx_info.add(); rx.channel=3
    rx.ns_time.seconds=1788114000; rx.ns_time.nanos=123456789
    fl.time.seconds=1788114001
    d=radio_of(fl,False)
    chk("freq_hz",d["freq_hz"],904500000); chk("channel",d["channel"],3)
    chk("sf",d["sf"],7); chk("bw_hz",d["bw_hz"],125000)
    chk("ts_src 0=ns_time",d["ts_src"],0)
    chk("ts_ns from ns_time",d["ts_ns"],1788114000123456789)

    print("frame 7: SYNTHESISED uplink with NO ns_time -- must fall back AND SAY SO")
    f2=frame_pb2.UplinkFrameLog()
    f2.tx_info.frequency=903900000
    r2=f2.rx_info.add(); r2.channel=0
    f2.time.seconds=1788114002; f2.time.nanos=500000000
    d2=radio_of(f2,False)
    chk("ts_src 1=frame log",d2["ts_src"],1)
    chk("ts_ns from frame log",d2["ts_ns"],1788114002500000000)
    chk("channel still read",d2["channel"],0)

    print("frame 8: SYNTHESISED downlink -- no rx_info, so channel MUST stay -1")
    dl=frame_pb2.DownlinkFrameLog()
    dl.tx_info.frequency=923300000
    dl.tx_info.modulation.lora.spreading_factor=7
    dl.tx_info.modulation.lora.bandwidth=500000
    dl.time.seconds=1788114003
    d3=radio_of(dl,True)
    chk("dl freq_hz",d3["freq_hz"],923300000); chk("dl bw_hz",d3["bw_hz"],500000)
    chk("dl channel absent",d3["channel"],-1)
    chk("dl ts_src 1=frame log",d3["ts_src"],1)

    print("frame 9: EMPTY frame log -- no clock at all must be DECLARED, not guessed")
    d4=radio_of(frame_pb2.UplinkFrameLog(),False)
    chk("ts_ns none",d4["ts_ns"],None); chk("ts_src 2=ingest",d4["ts_src"],2)

    print("\nSELFTEST %s"%("FAILED: %s"%fails if fails else "PASS"))
    return 1 if fails else 0

def dryrun(r,n):
    from collections import Counter
    tally=Counter(); found=0; adrack=0; bare_dl=0
    for key in r.scan_iter(match=STREAM_MATCH):
        eui=eui_of(key.decode())
        for eid,fields in r.xrevrange(key,count=n):
            for fk,fv in fields.items():
                down=fk.decode()=="down"
                m=(frame_pb2.DownlinkFrameLog if down else frame_pb2.UplinkFrameLog)()
                try: m.ParseFromString(fv)
                except Exception: continue
                phy=bytes(m.phy_payload)
                s=shape(phy,down)
                rr=radio_of(m,down)
                if s:
                    tag="down" if down else "up"
                    print("  RADIO eui=%s dir=%s freq=%d chan=%d sf=%d bw=%d ts_src=%d"
                          %(eui,tag,rr["freq_hz"],rr["channel"],rr["sf"],rr["bw_hz"],rr["ts_src"]))
                    if not down and s["adr_ack_req"]:
                        adrack+=1
                        print("  ADRACKREQ eui=%s fcnt=%d"%(eui,s["fcnt"]))
                    if down and s["mac_count"]==0:
                        bare_dl+=1
                        print("  BARE-DOWNLINK eui=%s fcnt=%d len=%d fctrl_adr=%d"%(eui,s["fcnt"],s["phy_len"],s["adr"]))
                    tally[(tag,"frames")]+=1
                for cid,args in mac_commands(phy,down):
                    tally[("down" if down else "up",NAME.get(cid,"0x%02x"%cid))]+=1
                    if cid==0x03:
                        found+=1
                        print("  LinkADR eui=%s dir=%s args=%s fcnt=%d"%(eui,"down" if down else "up",args.hex(),fcnt(phy)))
    print("=== MAC-command tally ===")
    for k,v in sorted(tally.items()): print("  ",k,v)
    print("LinkADR commands found:",found)
    print("ADRACKReq uplinks seen:",adrack)
    print("Bare (no-MAC) downlinks seen:",bare_dl)

def live(r,w):
    keys={}
    for key in r.scan_iter(match=STREAM_MATCH): keys[key]=b"$"
    print("live: tailing %d streams"%len(keys),flush=True); last=time.time(); beat=time.time()
    while True:
        if time.time()-last>60:
            try:
                for key in r.scan_iter(match=STREAM_MATCH): keys.setdefault(key,b"$")
            except redis.exceptions.RedisError as e:
                print("stream refresh failed: %s"%e,flush=True)
            last=time.time()
        if time.time()-beat>300:
            print("%s alive: tailing %d streams (silence on adr_control is EXPECTED on a converged network)"
                  %(time.strftime("%H:%M:%S"),len(keys)),flush=True)
            beat=time.time()
        # A blocking XREAD that returns nothing raises TimeoutError; that is the normal
        # idle path on a quiet network, NOT a fault. Letting it propagate is what crashed
        # this collector 14 times on 2026-08-18 and cost ~2.8 days of coverage.
        if not keys: time.sleep(5); continue
        try:
            batch=r.xread(keys,block=5000,count=200)
        except redis.exceptions.TimeoutError:
            continue
        except redis.exceptions.ConnectionError as e:
            # The ChirpStack redis container IP changes across a host reboot
            # (172.19.0.3 -> 172.19.0.7 observed), so re-resolve rather than die.
            print("redis connection lost (%s) - re-resolving"%e,flush=True)
            time.sleep(2)
            try:
                r,host=resolve_redis(); print("redis:",host,flush=True)
            except SystemExit:
                time.sleep(5)
            continue
        for key,entries in batch:
            eui=eui_of(key.decode())
            for eid,fields in entries:
                keys[key]=eid
                for fk,fv in fields.items():
                    down=fk.decode()=="down"
                    m=(frame_pb2.DownlinkFrameLog if down else frame_pb2.UplinkFrameLog)()
                    try: m.ParseFromString(fv)
                    except Exception: continue
                    phy=bytes(m.phy_payload)
                    s=shape(phy,down)
                    pts=[]
                    rr=radio_of(m,down)
                    sp=shape_point(phy,down,eui,rr)
                    if sp is not None: pts.append(sp)
                    la=linkadr_points(phy,down,eui,rr)
                    pts.extend(la)
                    if not pts: continue
                    try:
                        w.write(bucket=INFLUX_BUCKET,record=pts)
                    except Exception as e:
                        # Never let a write error kill the tail; the frame is already gone
                        # from Redis within ~5 min, but the process must survive.
                        print("%s influx write failed (%s) - continuing"%(time.strftime("%H:%M:%S"),e),flush=True)
                        continue
                    # Log only notable frames. Every uplink now writes a point, so
                    # logging all of them would bury the signal at 8 nodes x 30 s.
                    if la:
                        print("%s wrote %d LinkADR%s eui=%s"%(time.strftime("%H:%M:%S"),len(la),"Req" if down else "Ans",eui),flush=True)
                    elif down:
                        print("%s downlink eui=%s fcnt=%d fopts_len=%d mac_count=%d len=%d%s"
                              %(time.strftime("%H:%M:%S"),eui,s["fcnt"],s["fopts_len"],s["mac_count"],s["phy_len"],
                                "  <- BARE" if s["mac_count"]==0 else ""),flush=True)
                    elif s and s["adr_ack_req"]:
                        print("%s ADRACKReq eui=%s f_cnt_up=%d"%(time.strftime("%H:%M:%S"),eui,s["fcnt"]),flush=True)

def main():
    ap=argparse.ArgumentParser(); ap.add_argument("--dryrun",type=int,metavar="N")
    ap.add_argument("--selftest",action="store_true")
    a=ap.parse_args()
    if a.selftest: sys.exit(selftest())
    r,host=resolve_redis(); print("redis:",host,flush=True)
    if a.dryrun: dryrun(r,a.dryrun); return
    tok=open(TOKEN_FILE).read().strip()
    w=InfluxDBClient(url=INFLUX_URL,token=tok,org=INFLUX_ORG).write_api(write_options=SYNCHRONOUS)
    live(r,w)

if __name__=="__main__": main()
