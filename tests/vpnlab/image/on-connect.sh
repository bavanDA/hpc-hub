#!/bin/sh
# ocserv's connect-script and disconnect-script. The no-data switch holds only for the tunnel it was set on: a
# tunnel started again carries data again, as after a real Wi-Fi blip (vpn-up-but-no-data).
echo "$(date +%s) ${REASON:-} ${USERNAME:-} ${IP_REMOTE:-} ${DEVICE:-}" >> /run/lab/sessions.log
if [ "${REASON:-}" = connect ] && [ -e /run/lab/no-data-until-restart ]; then
    rm -f /run/lab/no-data-until-restart
    iptables -F LAB
fi
exit 0
