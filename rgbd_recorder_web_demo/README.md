# RGB-D 采集 Web 联调页

本目录是可独立分发的原生 HTML、CSS 和 JavaScript。页面请求同源的 `/v1/*`。平台同事可以按 `openapi.yaml` 更换 UI，或将这些接口接入已有平台。

网页代码属于采集工程，由设备 HTTP 服务提供。使用设备内置页面时，在工程根目录打开两个终端。

```bash
# 终端 1
bash scripts/start_rgbd_recorder.sh --api-mode
```

```bash
# 终端 2
bash scripts/start_rgbd_http_api.sh
```

在局域网访问 `http://<采集设备IP>:9527/`。通过默认启动脚本运行的设备，打开页面后会直接连接。启用令牌校验的设备，在设备上运行 `cat "${XDG_CONFIG_HOME:-$HOME/.config}/hmobot/rgbd-api.token"` 查看自动生成的令牌，然后在页面「连接设置」输入。若显式设置了 `RGBD_API_TOKEN`，使用该环境变量对应的令牌。

页面按手机宽度布局。可展开「RGB 取景」检查取景，开始采集后预览自动收起。先选择场景，再点击「开始采集」。采集中显示已保存的 RGB-D 组数和耗时，点击「停止并保存」后可查看本次结果。在「采集记录」中可以查看开始时间、组数和时长，也可以标注或下载场次文件。

数据采集依次调用设备状态、创建场次、查询、停止、标注和文件下载。创建场次使用字符串场景码和 `Idempotency-Key`，网络超时后用同一键重试。同一采集进程内复用该键会返回同一场次。
创建场次可附带 `capture_conditions`，供平台传入光照、拍摄距离等分类字段。已封存场次返回 `sn`、`capture_date`、`capture_conditions` 和取数路径 `storage_path`。

平台联调可先调用以下只读接口。示例适用于默认免令牌模式。启用鉴权后，请求头需携带 `Authorization: Bearer <令牌>`。

```bash
# 在采集设备上查看在线状态，其他电脑用设备 IP 替换 127.0.0.1
curl -fsS http://127.0.0.1:9527/v1/recorders
```

页面展开取景时请求 `GET /v1/preview/rgb`，收到 `200 image/jpeg` 即可显示 428×240 预览。设备每秒最多编码 15 帧。网页在下一次请求带上响应头 `X-RGBD-Preview-Frame` 的值，如 `?after=12`，等待新帧。暂时没有新帧时返回 `204`。首帧尚未到达时返回 `503`，可稍后重试。收起或切到后台后停止请求。查看历史用 `GET /v1/episodes`。若 `local_retention.data` 为真，页面标记「原始帧已归档」，仍可查看组数、时长和标注。

场景是 `000` 测试、`001` 取线、`002` 摆线、`003` 插接。
独立部署到平台时，为 `/v1/*` 配置同源反向代理。打开本地 HTML 文件无法连接 API。
