# Volume e2e 测试

这些测试连接真实的 UCloud Sandbox 环境，会创建 volume 和沙箱，并在结束时清理。

## 连接配置

API key、地域等连接配置直接使用 SDK 自己的环境变量，测试不会另外传入：

| 环境变量 | 说明 |
| --- | --- |
| `UCLOUD_SANDBOX_API_KEY` | API key，必填 |
| `UCLOUD_SANDBOX_REGION` | 地域，domain 为 `{region}.sandbox.ucloudai.com`，优先于 `UCLOUD_SANDBOX_DOMAIN` |
| `UCLOUD_SANDBOX_DOMAIN` | 直接指定 domain |
| `UCLOUD_SANDBOX_API_URL` | 覆盖管理 API 地址 |
| `UCLOUD_SANDBOX_VOLUME_API_URL` | 覆盖 volume content API 地址 |
| `UCLOUD_SANDBOX_INSECURE_HTTP` | 为 `true` 时使用 HTTP |

e2e 只在设置了 `UCLOUD_SANDBOX_API_KEY`，并且命令行选中了 `tests/e2e` 下的路径时运行。`poetry run pytest tests/` 默认仍然只跑单元测试；想一起跑 e2e，加 `--e2e`（或 `UCLOUD_SANDBOX_E2E=1`）。

## 测试参数

以下参数只影响测试本身，可以用命令行参数或环境变量设置，命令行优先。

| 参数 | 环境变量 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `--e2e` | `UCLOUD_SANDBOX_E2E=1` | 关 | 未选中 `tests/e2e` 时也运行 e2e |
| `--e2e-template` | `UCLOUD_SANDBOX_E2E_TEMPLATE` | `system/base` | 挂载测试用的沙箱模板 |
| `--e2e-sandbox-user` | `UCLOUD_SANDBOX_E2E_SANDBOX_USER` | `root` | 沙箱内执行命令的用户 |
| `--e2e-mount-path` | `UCLOUD_SANDBOX_E2E_MOUNT_PATH` | `/mnt/data` | 沙箱内挂载路径 |
| `--e2e-name-prefix` | `UCLOUD_SANDBOX_E2E_NAME_PREFIX` | `sdk-e2e` | 测试创建的 volume 名称前缀 |
| `--e2e-slow` | `UCLOUD_SANDBOX_E2E_SLOW=1` | 关 | 启用慢测试：通过 API 上传超过 1 GiB、释放空间后解除拦截、2 GiB 上限 |
| `--e2e-keep` | `UCLOUD_SANDBOX_E2E_KEEP=1` | 关 | 不清理资源，便于排查 |
| `--e2e-cleanup-stale` | `UCLOUD_SANDBOX_E2E_CLEANUP_STALE=1` | 关 | 开始前删除名称带前缀的残留 volume |
| `--e2e-max-volumes` | `UCLOUD_SANDBOX_E2E_MAX_VOLUMES` | `5` | 项目的 volume 个数上限，测试同时持有的 volume 不会超过它 |
| `--e2e-quota-timeout` | `UCLOUD_SANDBOX_E2E_QUOTA_TIMEOUT` | `180` | 每次等待异步用量统计或配额生效的最长秒数 |
| `--e2e-perf-size-mib` | `UCLOUD_SANDBOX_E2E_PERF_SIZE_MIB` | `4` | API 吞吐测试的文件大小（MiB），受本机到地域的带宽限制 |
| `--e2e-perf-sandbox-size-mib` | `UCLOUD_SANDBOX_E2E_PERF_SANDBOX_SIZE_MIB` | `128` | 沙箱内 dd / fio 测试的文件大小（MiB），走机房内网 |
| `--e2e-perf-rounds` | `UCLOUD_SANDBOX_E2E_PERF_ROUNDS` | `2` | 吞吐测试重复次数 |
| `--e2e-perf-small-files` | `UCLOUD_SANDBOX_E2E_PERF_SMALL_FILES` | `20` | 小文件测试的文件数 |
| `--e2e-perf-concurrency` | `UCLOUD_SANDBOX_E2E_PERF_CONCURRENCY` | `8` | 并发测试的 worker 数 |
| `--e2e-perf-report` | `UCLOUD_SANDBOX_E2E_PERF_REPORT` | 无 | 把性能结果写成 JSON |

## 运行

```bash
export UCLOUD_SANDBOX_API_KEY=...
export UCLOUD_SANDBOX_REGION=cn-wlcb

# 全部 e2e（不含慢测试）
poetry run pytest tests/e2e/volume -v

# 只跑不需要沙箱的 API 测试
poetry run pytest tests/e2e/volume -m "not sandbox and not perf"

# 容量测试，包括慢测试
poetry run pytest tests/e2e/volume -m capacity --e2e-slow

# 性能测试，输出表格并写 JSON 报告
poetry run pytest tests/e2e/volume -m perf -s --e2e-perf-report perf.json

# 在机房内或高带宽环境，可以加大数据量
poetry run pytest tests/e2e/volume -m perf -s \
  --e2e-perf-size-mib 256 --e2e-perf-sandbox-size-mib 1024
```

可用 marker：`e2e`、`sandbox`（会创建沙箱）、`capacity`、`slow`、`perf`。
项目最多只能有 5 个 volume，测试默认串行运行：每个用例结束时就删除它创建的 volume 和沙箱，同一时刻最多持有 3 个 volume。不要用 `-n`（pytest-xdist）并行，各 worker 互相看不到对方的 volume 数，容易超限。开始前项目里已有的 volume 也占名额，测试启动时会检查并给出警告。

## 覆盖的场景

- `test_volume_lifecycle.py`：默认 1 GiB / 指定容量创建，get_info / connect / list，重名 409，非法名称和容量，扩容、缩容或同容量报错、超出项目上限，删除与重复删除，不存在的 volume，错误 API key，`UCloudSandbox` 绑定客户端，异步版本。
- `test_volume_content.py`：文本、二进制、Unicode 内容与文件名，空文件，1 MiB 流式上传下载校验 sha256，默认属主与权限，`force` 语义（已存在 409、父目录缺失 404、不覆盖目录），`make_dir`，`list` 的 depth / limit / 413，元数据修改，rename 与冲突，递归删除，根目录保护，绝对与相对路径，`..` 和 NUL 路径拒绝，Range 读取与 416，并发写不同文件和同一文件，错误 API key，异步内容操作。
- `test_volume_sandbox.py`：挂载可见，沙箱写 API 读、API 写沙箱读（含 sha256 和权限），元数据双向可见，沙箱内创建的 symlink，API rename / remove 后沙箱可见，两个沙箱同时挂载互相可见、并发写入，沙箱销毁后数据持久，一个沙箱挂多个 volume，删除被挂载的 volume 返回 409，暂停 / 恢复后挂载仍可用，挂载不存在的 volume 失败。
- `test_volume_capacity.py`：容量通过配额异步控制，允许短暂超售。用量只通过 API 判断（沙箱内 `df` 看不到配额），大块数据都在沙箱内用 `dd` 写入（机房内网），API 只上传 256 KiB 的探测文件，所以耗时不受本机带宽影响。默认只跑两个用例，每次等待最长 `--e2e-quota-timeout` 秒：
  - API 用量随沙箱内写入 128 MiB 和删除而更新；
  - 一个 1 GiB volume 只填一次超过 1 GiB 的数据，然后依次检查：API 用量追上、沙箱内写入被拦截、API 上传返回 507 且已有文件不变、已写数据仍可读（文件大小以沙箱内 `du` 为准，JuiceFS 上 `stat` 可能偏大）、扩容到 2 GiB 后恢复写入。

  `--e2e-slow` 下额外运行：通过 API 直接上传超过 1 GiB、释放空间后解除拦截、2 GiB 上限同样生效。
- `test_volume_perf.py`：API 流式上传 / 下载吞吐，bytes 下载吞吐，4 KiB 随机 Range 读延迟，小文件写 / 读 / get_info / list 延迟与 ops/s，并发小文件写，并行大文件上传；沙箱内 dd 顺序读写和小文件创建 / stat / 删除，与沙箱本地盘对比；模板里有 fio 时额外测 4k 随机读写 IOPS。

性能测试只断言数据正确，不断言速度，结果在 pytest 结尾的 `volume IO performance` 段落中打印。
