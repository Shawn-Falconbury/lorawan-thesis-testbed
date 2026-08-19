#!/bin/bash
CHIP=gpiochip0
RESET=17
POWER_EN=18
PWRPID=/tmp/lgw_pwr.pid
RSTPID=/tmp/lgw_rst.pid
clean(){ for f in "$PWRPID" "$RSTPID"; do [ -f "$f" ] && kill "$(cat "$f")" 2>/dev/null; rm -f "$f"; done; }
case "$1" in
  start)
    clean
    nohup gpioset -C lgw_pwr -c "$CHIP" ${POWER_EN}=1 >/dev/null 2>&1 & echo $! > "$PWRPID"; disown
    sleep 0.15
    gpioset -t 100ms,0 -c "$CHIP" ${RESET}=1
    nohup gpioset -C lgw_rst -c "$CHIP" ${RESET}=0 >/dev/null 2>&1 & echo $! > "$RSTPID"; disown
    sleep 0.1
    ;;
  stop) clean ;;
esac
exit 0
