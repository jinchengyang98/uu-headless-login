# 官方 UU Linux 无物理显示器登录工具包

[English](README.md) | [**简体中文**](README.zh-CN.md)

版本：1.0.1。用于在没有物理显示器的 Ubuntu 服务器上，运行**官方 UU 客户端的正常图形登录界面**。

它不是免登录工具，也不是纯命令行登录。两种模式都使用 Xvfb 和 Openbox 启动官方 `/usr/bin/uuyc`：默认 `seat` 模式注册并激活 PAM/logind X11 会话；实验性 `background` 模式不绑定 TTY，也不激活座位。通过 SSH 转发的 noVNC 页面完成正常扫码或短信验证。

## 范围与限制

- 已验证环境：**Ubuntu 24.04 x86_64、官方 UU 4.48.7.27441-1**。
- 通用安装器尚未在全新服务器上完成端到端验证。
- 安装器允许 Ubuntu 22.04/24.04 amd64。22.04 是兼容目标，尚未实机验证；18.04、20.04、ARM、普通 Docker 容器不在本包支持范围。
- 需要完整 systemd、已有的非 root Linux 用户和用于安装的 sudo 权限。`seat` 模式还需要 PAM/logind、`seat0` 和可用虚拟终端；`background` 模式需要可用的用户级 systemd 管理器，以及单独安装好的官方客户端和依赖。
- 不安装完整 GNOME，不修改全局 PAM，不关闭 AppArmor，不要求物理显示器。官方软件本身可能安装其 AppArmor 规则、启动 root supervisor 和 socket。
- 这是已经跑通的兼容方案，**不是网易官方承诺支持的 headless 模式**。未来官方版本可能改变行为。登录成功也不代表远程音视频、硬件编码和重启后保持登录已经全部验证。
- **不包含 Tailscale、UU TURN 中转、VMess 或代理服务**；不修改它们的配置、ACL 或防火墙。
- 每台机器应由你正常重新登录。不会复制已有机器的账号、授权、设备身份或会话令牌。

## 1. 下载源码

```bash
git clone https://github.com/jinchengyang98/uu-headless-login.git
cd uu-headless-login
```

工具不会接管已有的 UU 图形会话；安装前请确认目标服务器没有正在使用的 UU 会话。

## 选择会话模式

- **`seat`（默认）**：用于没有正在使用的桌面的专用服务器，这是此前验证过的登录方案。可能改变活动 TTY，遇到已有图形会话会拒绝启动。没有模式字段的旧配置仍按 `seat` 解释。
- **`background`（实验性）**：用于在已有桌面旁尝试运行虚拟登录窗口。使用独立用户服务和 D-Bus 会话，不激活或恢复座位，不向用户管理器写入虚拟屏环境变量。这不能隔离官方 UU 系统级 supervisor 和共享控制 socket，也不保证两套官方 UU 独立共存或密钥环/portal 兼容性。需要强隔离时请用独立虚拟机。

### 后台模式：安装与运行

**此模式尚未在 GDM/GNOME 测试机验证。** 官方客户端必须先单独安装；它的安装程序可能启动服务或在现有桌面打开 GUI，不要为了测试而安装软件或中断正在使用的 UU 会话。后台安装器不会调用 apt 或官方安装程序：缺少系统依赖时只列出来，由你审核后单独安装。软件包是系统级安装，虚拟桌面进程才是以普通用户运行。

需要 `xvfb openbox x11vnc novnc websockify xauth fonts-wqy-microhei python3 dbus-user-session libpam-systemd iproute2 procps util-linux ca-certificates dbus-daemon`，以及官方 `uuyc`。在选定普通用户的登录会话里操作，将 `ubuntu` 换成实际用户名：

```bash
python3 install.py --check --mode background --user ubuntu
sudo python3 install.py --install --mode background --user ubuntu
uu-headless start
uu-headless access
uu-headless status
```

按提示输入 `INSTALL`。安装只添加工具文件并重新加载该用户的管理器，不启动会话、不启用自启动或 linger。后台模式不用 `--prepare` 和 `--vt`；默认显示器 `:99`、端口 `15900/16080` 均可配置，预检与安装使用相同参数。已有 UU GUI 或另一工具模式运行时会拒绝，不接管。两种模式共用一个工具安装位置，不能并排安装；切换需要明确停止、卸载辅助工具后重装，不要修改运行中服务的模式字段。

root 所有的单位文件位于 `/etc/systemd/user/uu-headless-login-background.service`，限制为配置中的用户运行。管理命令会转到该用户的 `systemctl --user`，即使通过 sudo 调用也是如此。日志、密码、Xauthority 和私有 `desktop-baseline.json` 存在 `~/.local/share/uu-headless-login-background/`。

```bash
systemctl --user status uu-headless-login-background.service --no-pager
journalctl --user -u uu-headless-login-background.service -n 80 --no-pager
uu-headless stop
```

网页登录使用下方第 5 步的 SSH 隧道和 noVNC 地址。`uu-headless enable` 只启用随用户管理器启动，不开启 linger，也不保证无人登录时开机可用或注销后保持运行；兼容性确认前不要启用。

监测器在启动 GUI 前记录实际活动 TTY、座位和相关用户级显示环境。基线变化或原本可读的基线变得不可读时，只停止本工具进程，不切回座位、不重写桌面环境。用户主动切换或注销也可能触发保护，不能据此认定是 UU 导致。TTY/座位无法监测时会提示。这是事后检测，不是沙箱，也不能保证官方服务不会造成瞬时变化；失败绝不自动切换到前台激活或共享桌面总线。

**需要分别验收**：启动/停止后物理桌面和环境不变；noVNC 内正常登录；另一台设备看到在线并实际通过端口映射传输数据。CLI 的 `running`/`isLoggedIn` 不足以证明成功，而且用户级 CLI 可能无法准确识别私有总线内的 GUI。锁屏、注销、重启需另外测试。若官方后端不兼容，应停止并使用虚拟机，不要开启前台激活兜底。

下方编号步骤除特别说明外均为 **seat 模式**。

## 2. 只读预检

下面命令假设你使用的非 root 用户名是 `ubuntu`，请按实际替换。使用 root SSH 登录时，也必须指定一个已有普通用户。

```bash
python3 install.py --check --user ubuntu
```

默认使用显示器 `:99`、虚拟终端 `tty2`、VNC 端口 `15900`、网页端口 `16080`。如果这些资源被占用，在检查和安装两条命令中使用相同参数：

```bash
python3 install.py --check --user ubuntu --display 98 --vt 3 --vnc-port 15901 --web-port 16081
```

遇到真实桌面会话时应改用另一台无桌面的服务器，不要为了通过检查强行关闭当前桌面。工具不会自动删除 X11 锁文件，也不会自动占用已登录的虚拟终端。

## 3. 下载并审核官方包

```bash
sudo apt-get update
sudo apt-get install --no-install-recommends python3 curl ca-certificates unzip
python3 install.py --prepare
```

`--prepare` **只下载，不执行安装器、不运行 deb 中的维护脚本**。固定使用官方 HTTPS 下载入口，并要求跳转也为 HTTPS：

- <https://api.nrd.nie.163.com/api/v1/release/dl/8?channel=gwqd>
- 官方安装入口：<https://uuyc.163.com/install.sh>
- 官方说明：<https://uuyc.163.com/help/linux_test.html>

下载的是当时官方提供的版本，不保证永远为本次测试版本。检查 `artifacts/package-review.json` 里的包名、架构、版本、依赖和 SHA-256。用编辑器查看同目录的 `control.txt`、`preinst.txt`、`postinst.txt`、`prerm.txt`、`postrm.txt` 等实际存在的维护脚本。

**注意：本包没有官方发布者签名验证能力。下载后的 SHA-256 仅用于识别文件与防止审核后被替换，并不证明发布者身份。信任链依赖你确认的官方 HTTPS 来源。** 工具包自身的校验摘要也用于完整性检查，不替代代码审核。

尤其注意官方卸载脚本：先前检查到的版本在卸载时会清理产品用户数据，不能把 `apt remove uuyc` 当成无损回滚。本工具的卸载命令不会调用官方卸载。

若新服务器已经安装好官方 `uuyc`，可跳过下载，安装时使用 `--use-installed-uuyc`。须先正常关闭已有 UU GUI，但不要为了在当前正在使用的服务器上测试而关闭它。

## 4. 安装工具和依赖

审核完毕后：

```bash
sudo python3 install.py --install --user ubuntu
```

或者复用已经安装的官方客户端：

```bash
sudo python3 install.py --install --user ubuntu --use-installed-uuyc
```

安装前会显示 apt 模拟计划，要求你在终端输入 `INSTALL`。若计划需要升级或移除现有软件包，会停止让你单独审核；不会静默进行大规模升级。只接受同版本已安装官方包，不自动降级或跨版本升级。

安装范围：

- Ubuntu 仓库依赖，包括 `xvfb openbox x11vnc novnc websockify xauth fonts-wqy-microhei`、Python 3、D-Bus/PAM 支持和基础检查工具。
- `/opt/uu-headless-login/`：3 个运行脚本。
- `/etc/uu-headless-login/config.json`：用户名、显示器与端口，不含账号密码。
- `/etc/systemd/system/uu-headless-login.service`：正式可管理的会话服务。
- `/usr/local/bin/uu-headless`：管理命令。

**安装完成不会自动启动虚拟桌面，也不会默认开机启动。** 官方 deb 自己的维护脚本可能启动官方服务。依赖安装失败会停止；已由 apt 安装的部分不会被自动卸载。

## 5. 启动与打开登录页面

```bash
sudo uu-headless start
sudo uu-headless access
```

`start` 创建虚拟 X11 会话并激活其虚拟终端。它会改变本机活动 seat 的 tty，适合没有正在使用的实体桌面的服务器；不会重启 Tailscale、关闭 SSH 或终止其他用户的会话。停止时尽力恢复原活动 tty，若期间有人切换了桌面则不抢回。

`access` 只在你自己的交互终端显示随机生成的 **VNC 访问密码**，不输出到非交互调用，也不会显示 UU 登录密码。

在你的电脑上建立 SSH 隧道，把 `SERVER` 换成服务器地址：

```bash
ssh -N -L 127.0.0.1:16080:127.0.0.1:16080 ubuntu@SERVER
```

保持隧道运行，然后在你电脑的浏览器打开：

<http://127.0.0.1:16080/vnc.html?autoconnect=1&resize=scale>

输入 `access` 显示的 VNC 密码，进入官方 UU 界面，使用正常的扫码或短信流程登录。SSH 是自定义端口时加 `-p 端口号`。本机 16080 被占用时，可把 `-L` 左侧端口改为 16081，然后访问本机 16081。

使用 Cursor Remote SSH 时，也可以在 Ports 中把服务器 `16080` 转发到本机；不要把转发可见性设置为公共。**无需在云安全组或 UFW 开放 15900/16080。**

二维码过期或提示已使用时，关闭登录弹窗后重新打开，获取新二维码；不要复用之前的截图。

## 6. 确认登录与日常管理

```bash
sudo uu-headless status
sudo systemctl status uu-headless-login.service --no-pager
```

官方状态应包含 `isLoggedIn: true`，并核对 `serviceStatus`、`networkStatus`。仅 `ActiveState=active` 代表虚拟环境运行，不代表账号已登录。也可在桌面所属用户下直接执行 `uuyc-cli status --json`。

```bash
sudo uu-headless stop      # 停止虚拟会话，不删除官方账号数据
sudo uu-headless start     # 再次启动；若已经运行则不重启
sudo uu-headless enable    # 可选：启用开机启动，不重启当前会话
sudo uu-headless disable   # 取消开机启动，不停止当前会话
```

请先确认正常登录，再自行决定是否开机启动。本次未验证重启后登录保持。虚拟服务不自动无限重启，避免反复抢占 seat 或冲击官方客户端；异常应先检查日志再手动启动。

`stop` 只停止本工具的 GUI/显示器及其子进程，不注销 UU 账号、不停止官方 socket/supervisor，也不承诺终止所有由官方守护进程处理的远程连接。要完全停用官方远程服务，应先确认没有人在使用，再依据官方服务说明操作。

## 安全与敏感文件

- Xvfb 带 Xauthority，并使用 `-nolisten tcp`。
- x11vnc 只监听 IPv4 `127.0.0.1`，明确使用 `-noipv6 -rfbportv6 -1`，避免额外 IPv6 默认监听器。
- noVNC/websockify 只监听 `127.0.0.1`；启动时还会检查实际监听地址。
- VNC 传统密码协议只支持 8 字符，不能代替加密传输或公共入口认证，因此**必须使用 SSH 隧道，不要公网暴露**。
- 本机其他用户也可以接触 loopback 端口；不适合不可信多租户服务器。VNC 登录后可操作整个该用户的桌面，不只是扫码页面。
- seat 模式运行数据放在桌面用户的 `~/.local/share/uu-headless-login/`，background 模式使用 `~/.local/share/uu-headless-login-background/`；目录 `0700`，文件 `0600`。包含访问密码、Xauthority、私有日志和环境恢复记录；不要上传 GitHub、放进 ZIP 或发给别人。
- 新启动会更新 Xauthority；已有随机 VNC 密码保留以便继续管理，不在命令行参数中泄露密码。

## 卸载这个辅助工具

```bash
sudo uu-headless uninstall
```

会先停止配置中的工具模式并取消自启动，再删除它自己的固定脚本、单位文件和配置。后台模式卸载需要目标用户管理器可用，以便仅停止和禁用对应的用户服务。**不会卸载官方 `uuyc`，不会删除 UU 登录信息，不会清理 apt 依赖，也不会自动删除私有日志和 VNC 密码。**

如果你确认不再需要，可由桌面所属用户在文件管理器中手动删除 `~/.local/share/uu-headless-login/`。这不是官方 UU 的账户目录。不要误删其他软件目录。

## 排错

- 已有 GUI/显示器/TTY 冲突：工具故意拒绝接管。不要在正在使用的机器上重装；选择空闲资源或专用无桌面服务器。
- 缺少 seat0/PAM session：不适用普通容器。检查 `loginctl`、`libpam-systemd`、D-Bus 和 `/dev/tty2`。不要直接修改全局 PAM 来掩盖警告。
- 服务退出：查看 `sudo journalctl -u uu-headless-login.service -n 80 --no-pager` 和用户私有目录中的 `xvfb.log`、`openbox.log`、`vnc.log`、`web.log`、`uuyc.log`。日志可能包含账号相关信息，分享前应脱敏。
- 官方 backend 未运行：检查 `uuyc.service`、`uuyc.socket`，不要在别人使用时重启它们。seat 模式还应检查 logind 会话的 `Type=x11` 和 `Active=yes`；background 模式不创建或激活这种会话，失败时不要用激活座位来绕过。不要直接以 root 启动 `uuyc_server`。
- 新官方版本不兼容：先停下来审核；不关闭安全机制、不盲目修改版本号、不假设旧版本账号文件可以拷贝复用。
- 非正常断电可能留下用户 systemd 环境或 display 锁；正常停止会有条件地恢复本工具改过的环境。异常情况下参考私有 `manager-before.json` 人工检查，不自动删除陌生锁文件。
