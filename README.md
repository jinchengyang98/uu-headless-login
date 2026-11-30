# Headless Login Toolkit for the Official UU Linux Client

[**English**](README.md) | [简体中文](README.zh-CN.md)

Version: 1.0.1. Run the **official UU client's normal graphical login interface** on an Ubuntu server without a physical monitor.

This is not a login bypass or a command-line-only login method. It registers a real X11 session through PAM/logind, runs Xvfb and Openbox, and launches the official `/usr/bin/uuyc` client. Complete the normal QR-code or SMS verification through a noVNC page accessed over an SSH tunnel.

## Scope and limitations

- Validated environment: **Ubuntu 24.04 x86_64 with official UU 4.48.7.27441-1**.
- The reusable installer has not yet been tested end to end on a fresh server.
- The installer accepts Ubuntu 22.04/24.04 amd64. Ubuntu 22.04 is a compatibility target, not a live-tested platform. Ubuntu 18.04/20.04, ARM, and ordinary Docker containers are outside this toolkit's scope.
- Requires a full systemd host, PAM/logind, `seat0`, an available virtual terminal, an existing non-root Linux user, and sudo access.
- Does not install a full GNOME desktop, modify global PAM configuration, disable AppArmor, or require a physical monitor. The official package may install its own AppArmor profile and start its root supervisor and socket.
- This is a working compatibility approach, **not a headless mode officially supported by NetEase**. Future client versions may behave differently. Successful login does not mean remote audio/video, hardware encoding, or login persistence across reboots have all been validated.
- **Does not include Tailscale, UU TURN relaying, VMess, or proxy services**, and does not change their configuration, ACLs, or firewall rules.
- Sign in normally on each server. Existing account data, authorizations, device identities, and session tokens are not copied between machines.

## 1. Get the source

```bash
git clone https://github.com/jinchengyang98/uu-headless-login.git
cd uu-headless-login
```

The toolkit will not take over an existing UU graphical session. Before installing, make sure the target server has no UU session currently in use.

## 2. Run a read-only preflight check

The examples use `ubuntu` as the non-root username. Replace it with your actual user. Even when connecting over SSH as root, you must specify an existing non-root user.

```bash
python3 install.py --check --user ubuntu
```

The defaults are display `:99`, virtual terminal `tty2`, VNC port `15900`, and web port `16080`. If these resources are occupied, use the same custom options for both the check and installation commands:

```bash
python3 install.py --check --user ubuntu --display 98 --vt 3 --vnc-port 15901 --web-port 16081
```

If a real desktop session is present, use a different headless server rather than forcibly closing the desktop just to pass the check. The toolkit will not automatically delete X11 lock files or take over virtual terminals with existing login sessions.

## 3. Download and review the official package

```bash
sudo apt-get update
sudo apt-get install --no-install-recommends python3 curl ca-certificates unzip
python3 install.py --prepare
```

`--prepare` **only downloads and prepares files for review; it does not install the package or execute its maintainer scripts**. It uses the official HTTPS download endpoint and requires redirects to use HTTPS as well:

- <https://api.nrd.nie.163.com/api/v1/release/dl/8?channel=gwqd>
- Official installer: <https://uuyc.163.com/install.sh>
- Official documentation: <https://uuyc.163.com/help/linux_test.html>

The download is whichever version the vendor currently provides, not necessarily the version validated above. Check the package name, architecture, version, dependencies, and SHA-256 in `artifacts/package-review.json`. Use an editor to review the extracted maintainer scripts in the same directory, such as `control.txt`, `preinst.txt`, `postinst.txt`, `prerm.txt`, and `postrm.txt`, where present.

**Important: this toolkit does not verify a publisher signature for the official package. The recorded SHA-256 identifies the downloaded file and detects changes after review; it does not authenticate the publisher. Trust depends on the official HTTPS source you verify.** The toolkit's own checksums likewise check integrity, not replace code review.

Pay particular attention to the official uninstall scripts: the inspected version removes product user data during uninstallation. Do not treat `apt remove uuyc` as a lossless rollback. This toolkit's uninstall command does not invoke the official uninstaller.

If official `uuyc` is already installed on the new server, skip the download and install with `--use-installed-uuyc`. Close any existing UU GUI normally first, but do not interrupt an active session merely to test this toolkit on a server currently in use.

## 4. Install the toolkit and dependencies

After reviewing the package:

```bash
sudo python3 install.py --install --user ubuntu
```

Or reuse an already installed official client:

```bash
sudo python3 install.py --install --user ubuntu --use-installed-uuyc
```

The installer shows an apt simulation and asks you to type `INSTALL` in your terminal. If the plan requires upgrading or removing existing packages, it stops for separate review instead of silently making broad changes. When using a downloaded package alongside an existing UU installation, the versions must match; automatic downgrades and cross-version upgrades are refused.

Installation includes:

- Ubuntu repository dependencies, including `xvfb openbox x11vnc novnc websockify xauth fonts-wqy-microhei`, Python 3, D-Bus/PAM support, and basic diagnostic tools.
- `/opt/uu-headless-login/`: three runtime scripts.
- `/etc/uu-headless-login/config.json`: username, display, and ports; no account passwords.
- `/etc/systemd/system/uu-headless-login.service`: the managed session service.
- `/usr/local/bin/uu-headless`: the management command.

**Installation does not start the virtual desktop or enable it at boot.** The official deb's own maintainer scripts may start official services. A dependency installation failure stops the installer; packages already installed by apt are not automatically removed.

## 5. Start the session and open the login page

```bash
sudo uu-headless start
sudo uu-headless access
```

`start` creates a virtual X11 session and activates its virtual terminal. It changes the active TTY on the local seat and is intended for servers without a physical desktop in use. It does not restart Tailscale, close SSH, or terminate other users' sessions. On shutdown, it attempts to restore the previous active TTY without taking the seat back if someone has switched desktops in the meantime.

`access` displays the randomly generated **VNC access password** only in your interactive terminal. It refuses non-interactive output and does not display your UU account password.

On your own computer, open an SSH tunnel, replacing `SERVER` with the server address:

```bash
ssh -N -L 127.0.0.1:16080:127.0.0.1:16080 ubuntu@SERVER
```

Keep the tunnel running, then open this URL in your computer's browser:

<http://127.0.0.1:16080/vnc.html?autoconnect=1&resize=scale>

Enter the VNC password shown by `access`, then sign in through the official UU interface using its normal QR-code or SMS flow. For a custom SSH port, add `-p PORT`. If local port 16080 is occupied, change the first port in `-L` to 16081 and open local port 16081 in your browser instead.

With Cursor Remote SSH, you can also forward server port `16080` locally through the Ports panel. Do not make the forwarded port public. **You do not need to open ports 15900/16080 in cloud security groups or UFW.**

If a QR code expires or is reported as already used, close and reopen the login dialog to obtain a fresh code. Do not reuse an old screenshot.

## 6. Verify login and manage the session

```bash
sudo uu-headless status
sudo systemctl status uu-headless-login.service --no-pager
```

Check for `isLoggedIn: true` in the official status, along with `serviceStatus` and `networkStatus`. `ActiveState=active` alone means the virtual environment is running, not that the account is signed in. You can also run `uuyc-cli status --json` directly as the desktop owner.

```bash
sudo uu-headless stop      # Stop the virtual session without deleting official account data
sudo uu-headless start     # Start again; do not restart an already running session
sudo uu-headless enable    # Optional: enable at boot without restarting the current session
sudo uu-headless disable   # Disable at boot without stopping the current session
```

Confirm login works before deciding whether to enable startup at boot. Login persistence across reboots has not been validated. The virtual session does not restart indefinitely on failure, avoiding repeated seat activation or repeated launches of the official client. Check the logs before starting it again manually.

`stop` stops only this toolkit's GUI/display and child processes. It does not sign out of UU, stop the official socket/supervisor, or guarantee that every remote connection handled by official daemons ends. To disable the official remote service completely, first confirm it is not in use, then follow the official service instructions.

## Security and sensitive files

- Xvfb uses Xauthority and `-nolisten tcp`.
- x11vnc listens only on IPv4 `127.0.0.1`, with explicit `-noipv6 -rfbportv6 -1` options to prevent an additional default IPv6 listener.
- noVNC/websockify listens only on `127.0.0.1`; actual listener addresses are checked during startup.
- Traditional VNC authentication supports only eight password characters. It is not a substitute for encrypted transport or authentication suitable for a public endpoint. **Always use an SSH tunnel; do not expose the service publicly.**
- Other local users can reach loopback ports. This toolkit is not suitable for servers shared with untrusted tenants. VNC access controls the user's entire desktop, not just the login page.
- Runtime data is stored in the desktop owner's `~/.local/share/uu-headless-login/`, with directory permissions `0700` and file permissions `0600`. It includes the access password, Xauthority, private logs, and environment recovery records. Do not upload it to GitHub, include it in archives, or share it with others.
- Each start refreshes Xauthority. The existing random VNC password is retained for continued access, and passwords are not passed as command-line arguments.

## Uninstall this toolkit

```bash
sudo uu-headless uninstall
```

This stops the toolkit, disables its startup at boot, and removes its own fixed scripts, unit file, and configuration. **It does not uninstall official `uuyc`, delete UU login data, remove apt dependencies, or automatically delete private logs and the VNC password.**

If you no longer need the remaining toolkit data, the desktop owner can manually delete `~/.local/share/uu-headless-login/` using a file manager. This is not the official UU account directory. Be careful not to delete unrelated directories.

## Troubleshooting

- **Existing GUI, display, or TTY conflict:** the toolkit deliberately refuses to take over. Do not reinstall over an active session; choose available resources or a dedicated headless server.
- **Missing seat0 or PAM session:** ordinary containers are not supported. Check `loginctl`, `libpam-systemd`, D-Bus, and `/dev/tty2`. Do not modify global PAM configuration merely to hide warnings.
- **Service exits:** inspect `sudo journalctl -u uu-headless-login.service -n 80 --no-pager` and the owner's private `xvfb.log`, `openbox.log`, `vnc.log`, `web.log`, and `uuyc.log` files. Logs may contain account information; redact them before sharing.
- **Official backend is not running:** check `uuyc.service`, `uuyc.socket`, and that the logind session has `Type=x11` and `Active=yes`. Do not launch `uuyc_server` directly as root.
- **A newer official version is incompatible:** stop and review the changes. Do not disable security controls, blindly change version identifiers, or assume older account files can be copied between installations.
- **Unexpected shutdown:** stale user-manager environment settings or display locks may remain. Normal shutdown conditionally restores settings changed by this toolkit. After an abnormal shutdown, inspect the private `manager-before.json` file before manual recovery; do not automatically delete unfamiliar lock files.
