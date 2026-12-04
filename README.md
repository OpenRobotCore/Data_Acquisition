# RGB-D 采集工程（ROS 2 Humble）

在 Ubuntu 22.04 上进入 `rgbd_recorder_workspace`。首次部署时准备依赖和构建：
```bash
bash scripts/prepare_rgbd_recorder.sh
```

看到 `SETUP_REUSED` 表示环境检查通过，已复用构建。准备脚本使用 Ubuntu 的 `/usr/bin/python3` 和 `python3-empy`，重新构建时会刷新本包的 CMake 缓存。随后选择终端、rqt 或 Web 其中一种入口启动采集。

在终端可直接采集：
```bash
bash scripts/start_rgbd_recorder.sh
bash scripts/start_rgbd_recorder.sh scene_code:=002
```
省略场景时，输入 `0` 测试、`1` 取线、`2` 摆线或 `3` 插接。显式传入 `scene_code` 会直接进入开始确认。
按回车或输入 `Y` 开始。终端实时显示已保存的 RGB-D 组数和耗时。再按回车或输入 `Y` 停止并保存，输入 `N` 后回车可继续采集。结束时会显示场次目录。

要用 rqt 采集，显式开启界面，再点击「Start Recording」：

```bash
bash scripts/start_rgbd_recorder.sh scene_code:=002 start_rqt:=true
```

| 场景码 | 场景 |
|---|---|
| 000 | 测试 |
| 001 | 取线 |
| 002 | 摆线 |
| 003 | 插接 |

新场次默认保存到 `data/<场景码>/<年月日>/<场景码>_<年月日>_<时分秒>_<SN>/`。
例如 `data/001/20261202/001_20261202_181527_SN001/`。按采集开始时刻取日期和时间。
`session_summary.json` 记录 `sn`、`scene_code`、`scene_name`、`capture_date`、开始和结束时间、组数、耗时及 `capture_conditions`。逐帧文件路径相对于场次目录。

准备和采集入口会检查 `/etc/hmobot/device.json` 与 `/etc/hmobot/upload.json`。首次缺设备配置时，在终端输入 6 位数字（例如 `000001`），脚本会创建所需目录，从 `config/` 的模板生成缺失配置，并写入 `SN000001`。写系统目录时可能需要 `sudo`。缺上传配置时单独生成该文件，设备配置继续使用。
隔离测试可用 `RGBD_DEVICE_CONFIG` 指定另一份配置。API 启动采集时可以附带 `capture_conditions`，例如 `{"lighting":"backlit","camera_distance_mm":300}`，同名字段覆盖设备默认值。缺省条件用空对象。
默认 Web 历史也能读取工程内 `data/` 中原有的扁平场次。

## Web 与 HTTP API

在工程根目录打开两个终端，分别保持以下进程运行。网页源码在 `rgbd_recorder_web_demo/`，工程根目录的 `rgbd_recorder_web_demo.zip` 可单独交付给平台同事。

```bash
# 终端 1 · 相机与 ROS 采集后端
bash scripts/start_rgbd_recorder.sh --api-mode
```

```bash
# 终端 2 · 网页与 HTTP API
bash scripts/start_rgbd_http_api.sh
```

浏览器访问 `http://127.0.0.1:9527/`。空场景允许平台在每轮开始时选择场景。
两个进程需要相同 ROS Domain 和数据目录。采集虚拟机默认使用
工程内的 `data/`。若自定义路径，分别传
`output_dir:=/path` 和 `--data-dir /path`。
网页上的「RGB 取景」可在采集前确认取景。HTTP 服务按需订阅 ROS 2 彩色图像话题，使用 RELIABLE QoS 读取最新图像，以最多 15 FPS 输出 428×240 JPEG。使用自定义相机话题时给 HTTP 脚本传 `--color-topic /path/to/image_raw`。关闭预览或切到后台标签页会停止取图，约三秒无请求后服务退订。网页成功开始采集时会自动收起预览。
HTTP 服务过滤正常状态和预览轮询日志，保留启停、标注、下载及其他 HTTP 错误日志。
启动脚本默认监听 `0.0.0.0:9527`，同时提供工程内 `rgbd_recorder_web_demo/` 页面和同源的 `/v1/` 接口。手机或其他电脑在可达的局域网内访问 `http://<采集设备IP>:9527/`。在设备上运行 `hostname -I` 查看 IP。
网页默认免令牌连接，能访问 9527 端口的客户端可以查看数据和控制采集。
需要令牌鉴权时，可用 `RGBD_API_REQUIRE_TOKEN=1 bash scripts/start_rgbd_http_api.sh` 启动。使用 systemd 时，将 `RGBD_API_REQUIRE_TOKEN=1` 写入 `${XDG_CONFIG_HOME:-$HOME/.config}/hmobot/rgbd-services.env`，再重启 `rgbd-http-api-lan.service`。运行 `cat "${XDG_CONFIG_HOME:-$HOME/.config}/hmobot/rgbd-api.token"` 查看自动生成的令牌，在网页「连接设置」输入。设置 `RGBD_API_TOKEN` 则启用鉴权并使用指定的令牌。
可用 `--host 127.0.0.1` 限定本机，或用 `--web-dir /path/to/web` 加载同事发布的页面。对外部署可使用 HTTPS 反向代理。接口说明在 `rgbd_recorder_web_demo/openapi.yaml`。


## 在新机器人上部署后台服务

把工程源码复制到新机器，并用实际采集账号登录 Ubuntu 22.04。迁移源码时只需要工程文件，新机器会重新构建。保留内置网页目录，准备脚本会提示填写新设备自己的 6 位 SN。
在工程根目录执行：

```bash
bash scripts/install_rgbd_services.sh --on-boot
```

脚本会运行准备流程，将工程里的两个服务模板安装到 `${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/`，记录当前工作区路径并启动服务。`--on-boot` 通过 `loginctl enable-linger` 让采集账号开机后无需登录即可启动。省略该参数也会启用两个服务，用户服务随账号登录启动。
新设备使用自己的 IP 和 9527 端口。默认免令牌访问。按需在 `${XDG_CONFIG_HOME:-$HOME/.config}/hmobot/rgbd-services.env` 写入 `ROS_DOMAIN_ID=12` 或 `RGBD_OUTPUT_DIR=/path/to/data`，再重启两个服务。

```bash
systemctl --user is-active rgbd-recorder-live.service rgbd-http-api-lan.service
systemctl --user status rgbd-recorder-live.service rgbd-http-api-lan.service
journalctl --user -u rgbd-recorder-live.service -u rgbd-http-api-lan.service -n 50 --no-pager
# 此 curl 适用于免令牌设备
curl -fsS http://127.0.0.1:9527/v1/recorders
```

接入上传服务器时，按设备配置 `/etc/hmobot/upload.json`、SSH 密钥和服务器公钥，再执行 `bash scripts/install_rgbd_services.sh --on-boot --with-upload` 一并安装上传与回收定时器。自定义数据目录时，在 `/etc/hmobot/rgbd-upload.env` 同样设置 `RGBD_OUTPUT_DIR`。

切换正在运行的旧临时服务时，先在网页停止并保存当前场次，再用以下命令停掉旧服务并重新安装。切换为终端或 rqt 采集时，只运行第一个命令即可。已安装的设备更新工程后，重新运行安装脚本，再在采集空闲时重启两个服务以加载改动。

```bash
systemctl --user stop rgbd-http-api-lan.service rgbd-recorder-live.service
bash scripts/install_rgbd_services.sh
```

## 封存与 rsync

`session_summary.json` 标记封存。封存后单帧截图会创建新场次。至少保存一组成对图像、
写入成功且正常结束时标记 `upload_ready`。旧格式、空场次和中断场次不进入上传批次。
正常封存后，独立低优先级进程按 `tar -cf` 的方式将整场写成无压缩 tar 包。例如原始帧保留在 `data/003/20261203/003_20261203_141049_SN000001/`，成品为 `raw/003/20261203/003_20261203_141049_SN000001.tar`。包内顶层目录为场次名。停止录制后即可开始下一场；打包在采集活跃时暂停，空闲后继续。临时包原子改名发布，源目录中不会留下归档包。磁盘不足时保留原始文件，解决后可用上传脚本重试打包。若自定义输出目录名为 `data`，归档包仍在其同级 `raw/`；其他目录名使用同级 `<目录名>.raw/`。
Web 结果标注保存在同级的 `.data.state/.labels/`。

默认同步配置为 `/etc/hmobot/upload.json`，模板在 `config/upload.example.json`。采集机需要 rsync，上传命令使用配置中的专用 SSH 密钥和服务器公钥。

在终端检查最新已封存场次，再正式同步：
```bash
bash scripts/upload_rgbd_sessions.sh --latest --dry-run
bash scripts/upload_rgbd_sessions.sh --latest
```
上传先写远端 `raw/.incoming/`，整包 SHA-256 核对通过后发布到 `raw/<场景码>/<年月日>/<场次>.tar`。
本地上传结果在 `.data.state/.upload_state/`，失败可重试。
已有的 `.tar.gz` 历史包沿用原文件和上传记录。指定场次用 `--episode <场次编号>`。直接运行脚本会选择全部符合条件的场次。
部署到机器人时，为实际运行同步任务的系统账号生成专用密钥，将公钥加入服务器授权列表，并配置服务器公钥。

### 采集优先的自动同步

采集开始时会等待本机上传交出带宽，正在传输的场次保留在服务器的 `raw/.incoming/`。采集结束后，自动上传等 30 秒空闲，再从旧到新补齐待传场次。共享 Wi‑Fi 默认限速为 1024 KiB/s，可在 `/etc/hmobot/upload.json` 调整 `bwlimit_kib` 和 `idle_grace_sec`。

```bash
bash scripts/upload_rgbd_sessions.sh --pending --dry-run  # 查看待传场次
bash scripts/upload_rgbd_sessions.sh --pending            # 空闲时先执行本地回收，再补传待传场次
```

将数采和定时服务配置为同一个系统用户，并使用同一个原始数据目录。在工程根目录以实际运行采集的账号安装并启用定时器。

```bash
printf 'RGBD_UPLOAD_WORKSPACE=%s\n' "$PWD" | sudo tee /etc/hmobot/rgbd-upload.env
sudo install -m 0644 systemd/rgbd-upload@.service systemd/rgbd-upload@.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now "rgbd-upload@$(id -un).timer"
systemctl list-timers 'rgbd-upload@*'
journalctl -u "rgbd-upload@$(id -un).service" -n 50 --no-pager
```

若采集后端使用自定义数据目录，在服务环境文件中填写同一个 `RGBD_OUTPUT_DIR`。日常手动同步也使用上传脚本，和定时任务共享采集互斥。

用密码手动联调时，先结束采集，再在工作区试跑：

```bash
rsync -rtv --dry-run raw/ hm@192.168.8.26:/data/Data_Acquisition/raw/
```

该命令可检查 rsync 连接及源路径。日常上传请使用上面的上传脚本，由脚本生成回收所需的校验记录。

## 设备端数据回收

现有上传定时器每轮 `--pending` 在设备空闲时检查本地 `data/` 和 `raw/`。两者各限 10 GiB，远端校验成功满 14 天的场次可回收。达到容量门槛时，从有可回收数据的最老采集日期开始，连续七个自然日为一批，低于门槛后停止选择下一批。录制中允许越过门槛；超限时暂停开新场，待补传与回收完成后可继续。原始帧、归档包分别计量。
回收只处理已封存、上传成功且远端正式包 SHA-256 一致的场次。设备保留场次摘要、标签和回收记录。旧上传记录通过一次远端校验补齐摘要值；历史 tar.gz 同样适用。中断、未上传及校验失败的数据继续保留，服务器归档由服务器管理。

```bash
# 只预览，列出本地候选场次与预计释放的字节数
bash scripts/upload_rgbd_sessions.sh --prune --dry-run
```

定时器会自动回收。需要立即执行时，在采集空闲后运行下面这条命令。正式执行会重新核验服务器上的归档，再删除符合条件的本地文件。

```bash
bash scripts/upload_rgbd_sessions.sh --prune
```

## ROS 接入

`start_camera:=false` 可复用已启动相机。`params_file:=/path/to/recorder.yaml` 可选择话题配置。
相机默认配置在 ROS 包内的 `config/`。
界面可单帧保存、开始录制、停止保存和查看落盘目录，持续录制默认尝试每 0.33 秒保存一组。
保留 `/set_recording`、`/save_one_frame`、`/recorder_status`，新增 `/episode_control` 管理场次。
