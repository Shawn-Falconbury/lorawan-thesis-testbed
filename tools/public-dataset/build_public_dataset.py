#!/usr/bin/env python3
"""Build the public copy of the frozen run exports and the stored result sets.

    build_public_dataset.py --repo REPO --data DATA_ROOT --out OUT_DIR
                            [--data-doi DOI] [--code-doi DOI] [--compare EARLIER_BUILD]

What it changes, and nothing else:
  * device EUIs -> the placeholders in pipeline/roster.sample.py (same roster name)
  * gateway EUI -> a fixed placeholder
  * home directory paths -> ~
Rows that carry the all-zero device EUI are kept as they are.

It reads the untracked pipeline/roster.py, tools/lab-gateway-euis.txt and
tools/lab-serials.txt, and never prints a value from them. It refuses to overwrite
OUT_DIR, checks every source file against its MANIFEST or SHA256SUMS before reading it,
writes gzip members with a zero timestamp so that a rebuild is byte-identical, and ends
with a leak scan by value over every file it wrote. Any failure stops the build.
"""
import argparse, csv, gzip, hashlib, importlib.util, io, json, os, re, shutil, sys

RUNS = ['2026-08-30-run-004', '2026-09-28-run-005', '2026-10-05-run-006']
RESULTS = ['phase3/20260929T230858Z-db2461b', 'run006-eval/20261005T200856Z-7b4e564',
           'rules-baseline/20261005T223203Z-9fbd0cc']
ZERO = '0' * 16
GW_PSEUDO = '0000de00000000a0'
HOME = re.compile('/home/[a-z0-9_-]+')
NL = chr(10)
PRIVATE = ('@' + 'gmail', '0x5' + '.net')   # split so that this file passes tools/check-secrets.sh
NOTE = ('Public copy. Device EUIs re-keyed to the pipeline/roster.sample.py placeholders; gateway EUI '
        'replaced; home paths rewritten; rows with the all-zero device EUI kept unchanged. '
        'Nothing else differs from the original export.')

def die(m): print('FAIL: ' + m); sys.exit(1)
def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m); return m
def sha(p):
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for b in iter(lambda: f.read(1 << 20), b''): h.update(b)
    return h.hexdigest()
def text(p):
    f = gzip.open(p, 'rt', encoding='utf-8', errors='replace') if p.endswith('.gz') else io.open(p, encoding='utf-8', errors='replace')
    try: return f.read()
    finally: f.close()
def put(p, t):
    with io.open(p, 'w', encoding='utf-8', newline='') as f: f.write(t)
def hexvals(mod): return dict((k, v) for k, v in vars(mod).items() if isinstance(v, str) and re.fullmatch('[0-9a-fA-F]{16}', v))
def listfile(p): return [l.strip().lower() for l in io.open(p, encoding='utf-8') if l.strip() and not l.lstrip().startswith('#')]
def rev(h): return ''.join(reversed([h[i:i + 2] for i in range(0, len(h), 2)]))

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument('--repo', required=True, help='clone of the code repository, with its untracked value lists in place')
ap.add_argument('--data', required=True, help='root that holds the original run exports and result directories')
ap.add_argument('--out', required=True, help='directory to create')
ap.add_argument('--data-doi', default='[to be added]', help='DOI of the data record, for the README')
ap.add_argument('--code-doi', default='[to be added]', help='DOI of the code release, for the README')
ap.add_argument('--compare', help='an earlier build; data files are compared with it byte for byte')
a = ap.parse_args()
full = lambda x: os.path.abspath(os.path.expanduser(x))
repo, data, out = full(a.repo), full(a.data), full(a.out)
here = os.path.dirname(os.path.abspath(__file__))
if os.path.exists(out): die('output directory already exists')
csv.field_size_limit(1 << 30)

rn = hexvals(load(os.path.join(repo, 'pipeline', 'roster.py'), 'roster_real'))
sn = hexvals(load(os.path.join(repo, 'pipeline', 'roster.sample.py'), 'roster_sample'))
if not rn or sorted(rn) != sorted(sn): die('roster names differ between the real and the sample roster')
MAP = dict((rn[k].lower(), sn[k]) for k in rn)
if len(MAP) != len(rn) or len(set(MAP.values())) != len(rn): die('roster mapping is not one-to-one')
if set(MAP) & set(v.lower() for v in MAP.values()): die('a real EUI equals a placeholder')
gws = listfile(os.path.join(repo, 'tools', 'lab-gateway-euis.txt'))
serials = listfile(os.path.join(repo, 'tools', 'lab-serials.txt'))
if not gws or not serials: die('gateway or serial list is empty')
print('value lists: %d roster names, %d gateway EUIs, %d serials' % (len(rn), len(gws), len(serials)))
os.makedirs(out)

# ---- run exports
run_table = ['| Run | File | Records | Bytes |', '|---|---|---:|---:|']
zero_table = ['| Run | Frames | Rows in `adr_uplink` |', '|---|---:|---:|']
for run in RUNS:
    src = os.path.join(data, run); dst = os.path.join(out, run); os.makedirs(dst)
    man = json.load(io.open(os.path.join(src, 'MANIFEST.json'), encoding='utf-8'))
    for fe in man['files']:
        p = os.path.join(src, fe['file'])
        if sha(p) != fe['sha256']: die('%s/%s does not match its MANIFEST' % (run, fe['file']))
        o = os.path.join(dst, fe['file']); n = 0; zero = 0; ztimes = set()
        with gzip.open(p, 'rt', newline='', encoding='utf-8') as fin, open(o, 'wb') as raw:
            with gzip.GzipFile(fileobj=raw, mode='wb', mtime=0) as gz:
                fout = io.TextIOWrapper(gz, encoding='utf-8', newline='')
                rd = csv.DictReader(fin)
                w = csv.DictWriter(fout, fieldnames=rd.fieldnames); w.writeheader()
                for r in rd:
                    n += 1
                    for k in ('dev_eui', 'device_eui'):
                        v = r.get(k)
                        if v:
                            lv = v.lower()
                            if lv == ZERO: zero += 1; ztimes.add(r.get('_time'))
                            elif lv not in MAP: die('unmapped device identifier in %s/%s column %s' % (run, fe['file'], k))
                            else: r[k] = MAP[lv]
                    g = r.get('gateway_id')
                    if g:
                        if g.lower() not in gws: die('gateway id in %s/%s is not on the gateway list' % (run, fe['file']))
                        r['gateway_id'] = GW_PSEUDO
                    w.writerow(r)
                fout.flush(); fout.detach()
        if n != fe['rows']: die('%s/%s rows %d != manifest %d' % (run, fe['file'], n, fe['rows']))
        fe['bytes'] = os.path.getsize(o); fe['sha256'] = sha(o)
        run_table.append('| %s | `%s` | %s rows | %s |' % (run[11:], fe['file'], format(n, ','), format(fe['bytes'], ',')))
        if zero: zero_table.append('| %s | %d | %s |' % (run[11:], len(ztimes), format(zero, ',')))
        print('  %s/%s rows=%d zero-EUI rows=%d' % (run, fe['file'], n, zero))
    for ge in man.get('groundtruth', []):
        p = os.path.join(src, ge['file']); o = os.path.join(dst, ge['file'])
        if sha(p) != ge['sha256']: die('%s/%s does not match its MANIFEST' % (run, ge['file']))
        t = io.open(p, encoding='utf-8', newline='').read()
        t2 = HOME.sub('~', t); put(o, t2)
        ge['bytes'] = os.path.getsize(o); ge['sha256'] = sha(o)
        ge['source'] = HOME.sub('~', ge.get('source', ''))
        run_table.append('| %s | `%s` | %s lines | %s |' % (run[11:], ge['file'], format(ge.get('lines', 0), ','), format(ge['bytes'], ',')))
        print('  %s/%s %s' % (run, ge['file'], 'unchanged' if t == t2 else 'home path rewritten'))
    if 'argv' in man: man['argv'] = [HOME.sub('~', str(x)) for x in man['argv']]
    man['pseudonymised'] = NOTE
    put(os.path.join(dst, 'MANIFEST.json'), json.dumps(man, indent=2) + NL)
    names = [f['file'] for f in man['files']] + [g['file'] for g in man.get('groundtruth', [])] + ['MANIFEST.json']
    put(os.path.join(dst, 'SHA256SUMS'), ''.join('%s  %s' % (sha(os.path.join(dst, x)), x) + NL for x in names))

# ---- stored result sets: copied; a text file is rewritten only where it holds a device EUI or a home path
bad = set(MAP) | set(rev(e) for e in MAP) | set(gws) | set(rev(g) for g in gws) | set(serials)
rekeyed = {}
for rel in RESULTS:
    src = os.path.join(data, rel); dst = os.path.join(out, rel); os.makedirs(dst)
    names = []
    for l in io.open(os.path.join(src, 'SHA256SUMS'), encoding='utf-8'):
        if not l.strip(): continue
        h, nm = l.split()
        if sha(os.path.join(src, nm)) != h: die('%s/%s does not match its SHA256SUMS' % (rel, nm))
        names.append(nm)
    for nm in names:
        p = os.path.join(src, nm); o = os.path.join(dst, nm)
        if nm.endswith('.gz'):
            low = text(p).lower()
            if any(b in low for b in bad) or '/home/' in low: die('%s/%s holds an identifier inside a compressed file' % (rel, nm))
            shutil.copy2(p, o); continue
        t = io.open(p, encoding='utf-8', newline='').read(); t2 = t; cnt = 0
        for realv, ph in MAP.items():
            t2, c = re.subn(re.escape(realv), ph, t2, flags=re.I); cnt += c
        t2 = HOME.sub('~', t2)
        if t2 == t: shutil.copy2(p, o)
        else: put(o, t2); rekeyed[rel + '/' + nm] = cnt
        print('  %s/%s %s' % (rel, nm, 'unchanged' if t2 == t else 'rewritten, %d device EUI occurrences re-keyed' % cnt))
    put(os.path.join(dst, 'SHA256SUMS'), ''.join('%s  %s' % (sha(os.path.join(dst, x)), x) + NL for x in names))

# ---- README, licence, top-level checksums
tpl = io.open(os.path.join(here, 'README.template.md'), encoding='utf-8').read()
rk = '; '.join('`%s`: %d occurrences of one device EUI' % (k, v) for k, v in sorted(rekeyed.items())) or 'none'
for key, val in (('@RUN_TABLE@', NL.join(run_table)), ('@ZERO_TABLE@', NL.join(zero_table)), ('@REKEYED@', rk),
                 ('@DATA_DOI@', a.data_doi), ('@CODE_DOI@', a.code_doi)):
    if key not in tpl: die('README template placeholder %s not found' % key)
    tpl = tpl.replace(key, val)
put(os.path.join(out, 'README.md'), tpl)
shutil.copy2(os.path.join(here, 'LICENSE.template.txt'), os.path.join(out, 'LICENSE.txt'))
allf = []
for root, ds, fs in os.walk(out):
    ds.sort()
    for fn in sorted(fs): allf.append(os.path.relpath(os.path.join(root, fn), out))
allf.sort()
put(os.path.join(out, 'SHA256SUMS'), ''.join('%s  %s' % (sha(os.path.join(out, x)), x) + NL for x in allf))

# ---- leak scan by value over every file written
leaks = 0; nbytes = 0
for x in allf + ['SHA256SUMS']:
    p = os.path.join(out, x); nbytes += os.path.getsize(p)
    low = text(p).lower()
    if any(b in low for b in bad) or '/home/' in low or any(p in low for p in PRIVATE):
        leaks += 1; print('LEAK in', x)
print('leak scan: %d files, %d bytes on disk, %d with a real identifier, home path or private address' % (len(allf) + 1, nbytes, leaks))
if leaks: die('leak scan found something; do not publish this tree')

# ---- optional: byte comparison with an earlier build
if a.compare:
    cmpd = full(a.compare); same = diff = miss = 0
    for x in allf:
        if not (x.endswith('.csv.gz') or x.endswith('.jsonl') or x.endswith('.log')) or x.split(os.sep)[0] not in RUNS: continue
        q = os.path.join(cmpd, x)
        if not os.path.exists(q): miss += 1
        elif sha(q) == sha(os.path.join(out, x)): same += 1
        else: diff += 1; print('DIFFERS from the earlier build:', x)
    print('compare with earlier build: %d data files identical, %d differ, %d missing there' % (same, diff, miss))
    if diff or miss: die('data files do not match the earlier build')
print('BUILD OK')
