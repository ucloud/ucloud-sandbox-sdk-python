# Template e2e 测试

这些测试连接真实的 UCloud Sandbox 环境，会构建自定义模板并用构建出的模板创建沙箱，验证上传文件、构建期命令、环境变量、工作目录、就绪命令、模板继承、构建失败、标签和异步构建等功能，结束时清理创建的沙箱和模板。

## 连接配置

API key、地域等连接配置直接使用 SDK 自己的环境变量，测试不会另外传入：

| 环境变量 | 说明 |
| --- | --- |
| `UCLOUD_SANDBOX_API_KEY` | API key，必填 |
| `UCLOUD_SANDBOX_REGION` | 地域，domain 为 `{region}.sandbox.ucloudai.com`，优先于 `UCLOUD_SANDBOX_DOMAIN` |
| `UCLOUD_SANDBOX_DOMAIN` | 直接指定 domain |
| `UCLOUD_SANDBOX_API_URL` | 覆盖管理 API 地址 |
| `UCLOUD_SANDBOX_INSECURE_HTTP` | 为 `true` 时使用 HTTP |

e2e 只在设置了 `UCLOUD_SANDBOX_API_KEY`，并且命令行选中了 `tests/e2e` 下的路径时运行。`poetry run pytest tests/` 默认仍然只跑单元测试；想一起跑 e2e，加 `--e2e`（或 `UCLOUD_SANDBOX_E2E=1`）。

## 测试参数

以下参数只影响测试本身，可以用命令行参数或环境变量设置，命令行优先。连接参数之外，模板测试主要用到：

| 参数 | 环境变量 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `--e2e` | `UCLOUD_SANDBOX_E2E=1` | 关 | 未选中 `tests/e2e` 时也运行 e2e |
| `--e2e-sandbox-user` | `UCLOUD_SANDBOX_E2E_SANDBOX_USER` | `root` | 从自定义模板创建的沙箱内读取文件和执行命令的用户 |
| `--e2e-name-prefix` | `UCLOUD_SANDBOX_E2E_NAME_PREFIX` | `sdk-e2e` | 测试创建的模板名称前缀，格式为 `{prefix}-{run_id}-t{n}-{label}` |
| `--e2e-cleanup-stale` | `UCLOUD_SANDBOX_E2E_CLEANUP_STALE=1` | 关 | 开始前删除名称带 `{prefix}-` 前缀的残留模板 |
| `--e2e-keep` | `UCLOUD_SANDBOX_E2E_KEEP=1` | 关 | 不清理资源，便于排查；构建出的模板也会保留 |

同样的参数在 volume / sandbox README 中也有说明。模板测试不使用 `--e2e-template`，每个用例都会从 `from_base_image()`（当前地域对应的内置基础镜像）构建自己的唯一名称模板；模板名称统一使用小写字母、数字和连字符。

## 运行

```bash
export UCLOUD_SANDBOX_API_KEY=...
export UCLOUD_SANDBOX_REGION=cn-wlcb

# 全部 template e2e
poetry run pytest tests/e2e/template -v

# 只跑构建功能（上传文件、命令、环境变量、就绪命令等）
poetry run pytest tests/e2e/template/test_template_build.py -v

# 只跑模板管理（exists、tag、异步构建）
poetry run pytest tests/e2e/template/test_template_management.py -v
```

可用 marker：`e2e`、`template`。模板构建在服务端执行，耗时取决于缓存和排队；template 用例默认 240 秒超时（`tests/e2e/template/support.py` 的 `TEMPLATE_TEST_TIMEOUT`），构建两个模板的用例单独放宽到 480 秒。测试默认串行运行，每个用例结束时就删除它创建的沙箱，整个会话结束时删除构建出的模板。不要用 `-n`（pytest-xdist）并行。

## 关于 start / ready 命令

模板构建的最后阶段会执行 `set_start_cmd` 的启动命令，然后**循环执行** ready 命令，直到它退出码为 0 才做快照；ready 命令没有内置超时。所以 ready 条件必须能稳定成立，否则构建会一直等到服务端 1 小时上限或本地超时：

- ready 命令访问的路径/文件要对启动命令运行的用户可读可写。用例里把就绪标记放在 `/tmp`，因为用 `make_dir(user="root")` 建的目录对非 root 用户不可写，曾导致 ready 检查永不通过、构建卡死。
- 启动命令应使用长期驻留的进程（如 `sleep infinity`、HTTP 服务），它会被快照下来，沙箱创建后继续运行。

## 覆盖的场景

- `test_template_build.py`：
  - `copy` 上传文件和带 `mode` 的脚本，`run_cmd` 在构建期执行并检查结果、权限和可执行性；
  - `set_envs` 设置的变量在后续构建命令中可见（SDK 文档注明模板环境变量仅用于构建期）；
  - `set_workdir` 和 `set_user` 作用于后续构建命令；
  - `make_dir`、`make_symlink`、`rename`、`remove` 等文件操作指令；
  - `set_start_cmd` 配合 `wait_for_file` 就绪命令，沙箱创建时等待启动脚本写出就绪文件且启动进程存活；
  - `set_start_cmd` 配合 `wait_for_url` 就绪命令，启动 Python HTTP 服务并验证可访问；
  - `from_template` 基于已有自定义模板继续构建，验证继承的文件和指令结果；
  - `from_dockerfile` 解析 Dockerfile 并构建，验证 `RUN` / `COPY` / `WORKDIR`；
  - `build_in_background` + `get_build_status` 轮询构建状态、构建日志以及产物；
  - 构建期命令失败时 `Template.build` 抛出 `BuildException`；
  - 客户端参数校验：只传 registry 用户名或密码、绝对路径或越界路径 `copy`、空模板名。
- `test_template_management.py`：
  - 构建前后 `Template.exists` 的结果，构建时指定 tag，`assign_tags` / `get_tags` / `remove_tags`；
  - 不存在的模板名 `Template.exists` 返回 `False`；
  - `AsyncTemplate.build` 构建模板并用 `AsyncSandbox` 从该模板创建沙箱验证构建结果。

构建结束时按以下顺序清理模板：先删除本次会话记录到的模板 ID，再列出项目模板，删除名称带本次 `run_id` 前缀的模板（覆盖构建失败、构建完成前 `BuildInfo` 未返回以及进程中断留下的模板）；`--e2e-cleanup-stale` 会在测试开始前额外删除更早运行留下的、名称带 `{prefix}-` 的模板。如果测试环境的管理 API 不支持列表或删除，清理失败会以 warning 形式报告，不影响用例结果。
