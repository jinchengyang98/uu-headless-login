# 官方 UU Linux 无物理显示器登录工具包

版本：1.0.0。用于在没有物理显示器的 Ubuntu 服务器上，运行**官方 UU 客户端的正常图形登录界面**。

它不是免登录工具，也不是纯命令行登录。实现路径是：系统 PAM/logind 注册真实 X11 会话 → Xvfb 虚拟显示器 → Openbox → 官方 `/usr/bin/uuyc`，通过 SSH 转发的 noVNC 页面完成正常扫码/短信验证。

## 范围与限制

- 既有方案已在 **Ubuntu 24.04 x86_64、官方 UU 4.48.7.27441-1** 上实际完成登录，且 `isLoggedIn=true`、`serviceStatus=running`。
- 本工具包做过离线自动化测试、服务文件校验和当前机器上的只读冲突检查；为保护现有连接，**没有在当前机器替换原会话，也没有在另一台干净服务器上端到端安装验证**。
- 安装器允许 Ubuntu 22.04/24.04 amd64。22.04 是兼容目标，尚未实机验证；18.04、20.04、ARM、普通 Docker 容器不在本包支持范围。
- 需要完整 systemd、PAM/logind、`seat0`、可用虚拟终端、已有的非 root Linux 用户和 sudo 权限。
- 不安装完整 GNOME，不修改全局 PAM，不关闭 AppArmor，不要求物理显示器。官方软件本身可能安装其 AppArmor 规则、启动 root supervisor 和 socket。
- 这是已经跑通的兼容方案，**不是网易官方承诺支持的 headless 模式**。未来官方版本可能改变行为。登录成功也不代表远程音视频、硬件编码和重启后保持登录已经全部验证。
- **不包含 Tailscale、UU TURN 中转、VMess 或代理服务**；不修改它们的配置、ACL 或防火墙。
- 每台机器应由你正常重新登录。不会复制已有机器的账号、授权、设备身份或会话令牌。

## 1. 上传并解压

将 `uu-headless-login-1.0.0.zip` 和旁边的 `.sha256` 文件上传到新服务器，在两者所在目录执行：

```bash
sha256sum -c uu-headless-login-1.0.0.zip.sha256
unzip uu-headless-login-1.0.0.zip
cd uu-headless-login
```

不要在已运行此次实验版 UU 虚拟会话的机器上直接覆盖安装。工具会拒绝接管已有 GUI 或冲突显示器，而不是帮你停止它们。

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
- 运行数据放在桌面用户的 `~/.local/share/uu-headless-login/`，目录 `0700`，文件 `0600`。包含访问密码、Xauthority、私有日志和环境恢复记录；不要上传 GitHub、放进 ZIP 或发给别人。
- 新启动会更新 Xauthority；已有随机 VNC 密码保留以便继续管理，不在命令行参数中泄露密码。
- 本 ZIP 采用明确文件白名单构建，不包含官方 deb、UU 用户目录、VNC 密码、日志、二维码、SSH 私钥或测试服务器地址。

## 卸载这个辅助工具

```bash
sudo uu-headless uninstall
```

会先停止/取消开机启动本工具，再删除它自己的固定脚本、单位文件和配置。**不会卸载官方 `uuyc`，不会删除 UU 登录信息，不会清理 apt 依赖，也不会自动删除私有日志和 VNC 密码。**

如果你确认不再需要，可由桌面所属用户在文件管理器中手动删除 `~/.local/share/uu-headless-login/`。这不是官方 UU 的账户目录。不要误删其他软件目录。

## 排错

- 已有 GUI/显示器/TTY 冲突：工具故意拒绝接管。不要在正在使用的机器上重装；选择空闲资源或专用无桌面服务器。
- 缺少 seat0/PAM session：不适用普通容器。检查 `loginctl`、`libpam-systemd`、D-Bus 和 `/dev/tty2`。不要直接修改全局 PAM 来掩盖警告。
- 服务退出：查看 `sudo journalctl -u uu-headless-login.service -n 80 --no-pager` 和用户私有目录中的 `xvfb.log`、`openbox.log`、`vnc.log`、`web.log`、`uuyc.log`。日志可能包含账号相关信息，分享前应脱敏。
- 官方 backend 未运行：检查 `uuyc.service`、`uuyc.socket`、logind 会话的 `Type=x11` 和 `Active=yes`；不要直接以 root 启动 `uuyc_server`。
- 新官方版本不兼容：先停下来审核；不关闭安全机制、不盲目修改版本号、不假设旧版本账号文件可以拷贝复用。
- 非正常断电可能留下用户 systemd 环境或 display 锁；正常停止会有条件地恢复本工具改过的环境。异常情况下参考私有 `manager-before.json` 人工检查，不自动删除陌生锁文件。

## 开发和重新打包

运行脚本仅使用 Python 标准库，不需 pip 包。系统依赖在 `install.py` 的 `PACKAGES` 中集中声明，由 Ubuntu 的受信 apt 仓库解析版本，不跨发行版强行锁死版本。

```bash
python3 -B -m unittest discover -s tests -v
python3 -B build.py
```

构建产物写到源码相邻的 `uu-headless-login-dist/`，包含 ZIP、SHA-256 和独立文件清单。重新打包也只会包含白名单源码，不会纳入 `artifacts/`、运行数据或未知文件。
