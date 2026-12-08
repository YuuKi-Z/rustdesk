#!/usr/bin/env bash
set -euo pipefail
[[ "$GITHUB_ACTIONS:$RUNNER_ENVIRONMENT" == "true:github-hosted" ]]
export DEBIAN_FRONTEND=noninteractive
install -d -m 0755 /opt/rd-audio/{stock,host,bin}
install -m 0755 picker_bridge.py picker_ui.py spectrum.py /opt/rd-audio/bin/
curl -fsSL --retry 3 --output /opt/rd-audio/stock.deb https://github.com/rustdesk/rustdesk/releases/download/1.5.5/rustdesk-1.5.5-x86_64.deb
echo '351ad84e10042e061170287ef5332c9fd8d2c8a41596441ea1fefbc452f4f26f  /opt/rd-audio/stock.deb' | sha256sum -c
dpkg-deb -x /opt/rd-audio/stock.deb /opt/rd-audio/stock
systemctl mask --runtime lightdm.service
apt-get update -qq
if [[ "$1" == pipewire ]]; then
    backend=(pipewire pipewire-pulse wireplumber)
    distlibs=(libgtk-3-0t64 libasound2t64)
else
    backend=(pulseaudio)
    distlibs=(libgtk-3-0 libasound2)
fi
apt-get install --no-install-recommends -y "${backend[@]}" "${distlibs[@]}" pulseaudio-utils \
    dbus-x11 xserver-xorg-core xserver-xorg-video-dummy lightdm lightdm-gtk-greeter \
    x11-xserver-utils x11-utils xauth xdotool wmctrl at-spi2-core python3-pyatspi python3-pil python3-numpy tesseract-ocr tesseract-ocr-eng xvfb openbox xterm libgl1-mesa-dri libxdo3 \
    libxfixes3 libxcb-shape0 libxcb-randr0 libxcb-xfixes0 libnotify4 libva2 libva-drm2 libva-x11-2 \
    libgstreamer-plugins-base1.0-0 libayatana-appindicator3-1 libsecret-1-0 libglu1-mesa
if [[ ! -x /usr/bin/pulseaudio ]]; then
    # The viewer on PipeWire uses a second, independent pipewire-pulse instance.
    command -v pipewire-pulse
fi
rd=/opt/rd-audio/stock/usr/share/rustdesk
LD_LIBRARY_PATH="$rd/lib" ldd "$rd/rustdesk" > /tmp/rd-audio-ldd.txt
LD_LIBRARY_PATH="$rd/lib" ldd "$rd/lib/librustdesk.so" >> /tmp/rd-audio-ldd.txt
if grep 'not found' /tmp/rd-audio-ldd.txt; then exit 1; fi
for user in rdhost rdpeer; do
    useradd -m -s /bin/bash "$user"
    uid=$(id -u "$user")
    install -d -m 0700 -o "$user" -g "$user" "/tmp/rd-audio-$uid"
done
getent group nopasswdlogin >/dev/null || groupadd -r nopasswdlogin
usermod -aG nopasswdlogin rdhost
cat >/etc/X11/xorg.conf <<'EOF'
Section "Device"
 Identifier "qa-dummy"
 Driver "dummy"
 VideoRam 256000
EndSection
Section "Monitor"
 Identifier "qa-monitor"
 HorizSync 15-100
 VertRefresh 50-100
 Modeline "1024x768" 65.00 1024 1048 1184 1344 768 771 777 806 -HSync -VSync
EndSection
Section "Screen"
 Identifier "qa-screen"
 Device "qa-dummy"
 Monitor "qa-monitor"
 DefaultDepth 24
 SubSection "Display"
  Depth 24
  Modes "1024x768"
 EndSubSection
EndSection
EOF
cat >/usr/share/xsessions/rd-audio.desktop <<'EOF'
[Desktop Entry]
Name=RustDesk Synthetic Test
Exec=/usr/local/bin/rd-audio-session
Type=Application
DesktopNames=RDTEST
EOF
cat >/usr/local/bin/rd-audio-session <<'EOF'
#!/bin/sh
umask 077
python3 -c 'import json,os; print(json.dumps({k:os.environ.get(k,"") for k in ("DISPLAY","XAUTHORITY","XDG_SESSION_ID","DBUS_SESSION_BUS_ADDRESS")}))' > "$HOME/.rd-synthetic-session.json"
exec openbox
EOF
chmod 0755 /usr/local/bin/rd-audio-session
install -d /etc/lightdm/lightdm.conf.d
cat >/etc/lightdm/lightdm.conf.d/99-synthetic-qa.conf <<'EOF'
[LightDM]
logind-check-graphical=false
start-default-seat=true
[Seat:*]
autologin-user=rdhost
autologin-user-timeout=0
autologin-session=rd-audio
user-session=rd-audio
greeter-session=lightdm-gtk-greeter
xserver-command=Xorg -nolisten tcp -noreset
EOF
systemctl unmask --runtime lightdm.service
systemctl start lightdm.service
ready=0
for i in {1..45}; do
    active=$(loginctl show-seat seat0 -p ActiveSession --value 2>/dev/null || true)
    if [[ -s /home/rdhost/.rd-synthetic-session.json && -n "$active" ]] && [[ "$(loginctl show-session "$active" -p Name --value)" == rdhost ]]; then ready=1; break; fi
    sleep 1
done
if (( ! ready )); then
    loginctl list-sessions || true
    journalctl -u lightdm --no-pager -n 30 || true
    tail -70 /var/log/lightdm/lightdm.log || true
    tail -40 /var/log/lightdm/x-0.log || true
    exit 1
fi
loginctl show-session "$active" -p Name -p Active -p Type -p Seat -p Display
ip netns add rd-audio-e2e
ip -n rd-audio-e2e link set lo up
ip -n rd-audio-e2e -brief address
for label in game chat music late; do install -m 755 "$(command -v paplay)" "/opt/rd-audio/bin/rd$label"; done
