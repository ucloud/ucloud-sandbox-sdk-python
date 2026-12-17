# Sandbox e2e 测试

这些测试连接真实的 UCloud Sandbox 环境，会创建沙箱并执行命令、读写文件、暂停/恢复、修改超时、触发 auto resume 和网络策略，结束时自动清理。

## 连接配置

API key、地域等连接配置直接使用 SDK 自己的环境变量，测试不会另外传入：

| 环境变量 | 说明 |
| --- | --- |
| `UCLOUD_SANDBOX_API_KEY` | API key，必填 |
| `UCLOUD_SANDBOX_REGION` | 地域，domain 为 `{region}.sandbox.ucloudai.com`，优先于 `UCLOUD_SANDBOX_DOMAIN` |
| `UCLOUD_SANDBOX_DOMAIN` | 直接指定 domain |
| `UCLOUD_SANDBOX_API_URL` | 覆盖管理 API 地址 |
| `UCLOUD_SANDBOX_VOLUME_API_URL` | 覆盖 volume content API 地址（sandbox 测试不使用） |
| `UCLOUD_SANDBOX_INSECURE_HTTP` | 为 `true` 时使用 HTTP |

e2e 只在设置了 `UCLOUD_SANDBOX_API_KEY`，并且命令行选中了 `tests/e2e` 下的路径时运行。`poetry run pytest tests/` 默认仍然只跑单元测试；想一起跑 e2e，加 `--e2e`（或 `UCLOUD_SANDBOX_E2E=1`）。

## 测试参数

以下参数只影响测试本身，可以用命令行参数或环境变量设置，命令行优先。

| 参数 | 环境变量 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `--e2e` | `UCLOUD_SANDBOX_E2E=1` | 关 | 未选中 `tests/e2e` 时也运行 e2e |
| `--e2e-template` | `UCLOUD_SANDBOX_E2E_TEMPLATE` | SDK 默认 `system/base` | 测试使用的沙箱模板 |
| `--e2e-sandbox-user` | `UCLOUD_SANDBOX_E2E_SANDBOX_USER` | `root` | 沙箱内执行命令和文件操作的用户 |
| `--e2e-state-timeout` | `UCLOUD_SANDBOX_E2E_STATE_TIMEOUT` | `120` | 等待沙箱进入暂停、销毁、恢复等状态的最长秒数 |
| `--e2e-network-allowed-ip` | `UCLOUD_SANDBOX_E2E_NETWORK_ALLOWED_IP` | `223.5.5.5` | 网络策略测试中应当可达的公网 IP |
| `--e2e-network-blocked-ip` | `UCLOUD_SANDBOX_E2E_NETWORK_BLOCKED_IP` | `223.6.6.6` | 网络 allow/deny 测试使用的第二个公网 IP |
| `--e2e-keep` | `UCLOUD_SANDBOX_E2E_KEEP=1` | 关 | 不清理资源，便于排查 |
| `--e2e-cleanup-stale` | `UCLOUD_SANDBOX_E2E_CLEANUP_STALE=1` | 关 | 开始前删除名称带前缀的残留 volume |

网络策略测试需要沙箱能访问公网。测试开始时会用默认网络创建一个基准沙箱探测两个 IP，如果当前环境访问不到对应 IP 会跳过相关用例，可以通过上面的 `--e2e-network-*-ip` 换成当前环境可达的公网 IP。默认使用国内可访问的 `223.5.5.5` 和 `223.6.6.6`。

filesystem-only snapshot 相关用例会先探测当前模板是否支持 `autoPauseMemory=false`；如果服务端返回类似“requires a Firecracker release with filesystem-only snapshot support”的错误，这两个用例会自动跳过并给出原因，等模板升级后会自动开始执行。

## 运行

```bash
export UCLOUD_SANDBOX_API_KEY=...
export UCLOUD_SANDBOX_REGION=cn-wlcb

# 全部 sandbox e2e
poetry run pytest tests/e2e/sandbox -v

# 只跑命令和文件读写
poetry run pytest tests/e2e/sandbox/test_sandbox_commands.py tests/e2e/sandbox/test_sandbox_filesystem.py -v

# 只跑生命周期（暂停、超时、auto resume）
poetry run pytest tests/e2e/sandbox/test_sandbox_timeout.py tests/e2e/sandbox/test_sandbox_pause.py tests/e2e/sandbox/test_sandbox_lifecycle.py -v

# 只跑网络配置
poetry run pytest tests/e2e/sandbox/test_sandbox_network.py -v

# 当前环境公网 IP 不同，指定可达 IP
poetry run pytest tests/e2e/sandbox/test_sandbox_network.py --e2e-network-allowed-ip 223.5.5.5 --e2e-network-blocked-ip 119.29.29.29
```

可用 marker：`e2e`、`sandbox`。测试默认串行运行，每个用例结束时就删除它创建的沙箱，不要用 `-n`（pytest-xdist）并行。

## 覆盖的场景

- `test_sandbox_create.py`：默认创建与运行状态，timeout / metadata / envs，显式模板，按 metadata 和 state 查询 list，按实例和 ID kill、重复 kill、已销毁沙箱的 get_info / connect / set_timeout / pause 报错，非法 API key，`UCloudSandbox` 绑定客户端，lifecycle 参数校验，异步 `AsyncSandbox` 创建 / 命令 / 文件 / 暂停 / 恢复。
- `test_sandbox_commands.py`：stdout / stderr / exit code，非零退出抛 `CommandExitException`，envs 和 cwd，流式回调，命令超时，后台命令与 `commands.list` / kill，stdin 发送与 close_stdin，断开后连接运行中的命令。
- `test_sandbox_filesystem.py`：文本 / 二进制 / 空文件读写，自动创建父目录与覆盖写，批量写入和流式上传，流式下载与 gzip，list depth / exists / get_info，make_dir / rename / remove，不存在路径报错。
- `test_sandbox_timeout.py`：`set_timeout` 延长 end_at，创建时 timeout 到期自动销毁，缩短超时后销毁，先缩短再延长能继续存活。
- `test_sandbox_pause.py`：暂停状态切换、重复暂停返回 False、暂停时不可访问，恢复后文件和后台进程仍在，静态 `Sandbox.pause` / `Sandbox.connect`，暂停沙箱出现在 paused 列表，`keep_memory=False` 恢复后冷启动（boot_id 变化），销毁暂停中的沙箱。
- `test_sandbox_lifecycle.py`：`on_timeout: pause` 且 `auto_resume: False` 等待超时后暂停、需显式 connect 恢复，默认 `keep_memory` 恢复保留内存，filesystem-only 暂停后冷启动，`auto_resume: True` 时通过 HTTP 请求唤醒暂停的沙箱。
- `test_sandbox_network.py`：创建时 `deny_out` 指定 IP、`allow_out` 优先于全拒绝、全拒绝、`allow_internet_access=False`，`update_network` 添加/清空规则和开关互联网访问，`allow_public_traffic` 关闭时需要 traffic token、开启时免 token，`get_info` 返回的 network / allow_internet_access，`mask_request_host` 改写 Host header。
