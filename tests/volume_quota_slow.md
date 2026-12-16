# Volume 用量统计滞后问题报告

## 1. 问题概述

在沙箱中向挂载的 volume 写入数据后，volume 管理 API 返回的 `usedSizeGiB`（CLI `vol ls` 的 `Used (GiB)` 列）经常没有包含最近一次写入。

- 判定标准：写入完成后 2 秒内用量没有更新，即视为异常。
- 典型表现：用量总是落后一次写入，最近一次写入的数据要等到下一次写入后才被统计。
- 如果之后没有新的写入，用量会一直停在旧值。观察过的最长时间是 2 分钟以上，期间一直没有补上。
- 数据本身没有丢失：content API 能看到文件，文件大小正确，只是用量统计不对。
- 现象时有时无。同一批 volume 中有的正常、有的异常，同一个 volume 也会时好时坏。短时间内连续创建多个 volume 时更容易出现。

影响：

- 基于用量的容量判断不准，`Available (GiB)` 偏大。
- e2e 测试中依赖用量统计的容量用例会失败。

## 2. 环境

- 地域：`<请补充测试所用地域>`
- 测试时间：2026-12-10 18:41 至 19:06（UTC+8）
- 客户端：`ucloud-sandbox-cli`。SDK（`Volume.get_info` / `Volume.list`）读到的值和 CLI 一致，问题和客户端无关。
- 项目 volume 数量上限：5
- 沙箱内 NFS 挂载（默认参数）：

```
192.0.2.1:/<volume-name> on /workspace type nfs (rw,relatime,vers=3,rsize=1048576,wsize=1048576,namlen=255,acregmin=1,acregmax=1,acdirmin=1,acdirmax=1,hard,nolock,proto=tcp,port=2049,timeo=600,retrans=2,sec=sys,mountaddr=192.0.2.1,mountvers=3,mountport=2049,mountproto=tcp,local_lock=all,addr=192.0.2.1)
```

- 宿主机 JuiceFS 挂载：

```
/usr/local/bin/juicefs mount "${JUICEFS_META_URL}" --subdir "${JUICEFS_SUBDIR}" -o writeback_cache --max-uploads=32 --buffer-size=512M --writeback --cache-dir=/var/cache/juicefs --enable-xattr /var/lib/orchestrator/remote/volume-juicefs
```

- 链路：沙箱 NFS 客户端 → E2B NFS proxy → 宿主机 JuiceFS FUSE 挂载 → 元数据引擎和对象存储

## 3. 最小复现步骤

每次写入 10 MiB 随机数据，对应 `0.0098 GiB`。每次写完等 2 秒，再查看用量。

```bash
alias usc='ucloud-sandbox-cli'

# 1. 创建 volume，并创建挂载它的沙箱
usc vol create quota-repro
usc sbx cr --timeout 600 --mount 'quota-repro:/workspace' --detached
# 输出：Sandbox created: <SANDBOX_ID>

# 2. 第一次写入，2 秒后查看
usc sbx exec <SANDBOX_ID> 'dd if=/dev/urandom of=/workspace/f1.bin bs=1M count=10 2>/dev/null'
sleep 2; usc vol ls          # 期望 0.0098，异常时为 0

# 3. 第二次写入，2 秒后查看
usc sbx exec <SANDBOX_ID> 'dd if=/dev/urandom of=/workspace/f2.bin bs=1M count=10 2>/dev/null'
sleep 2; usc vol ls          # 期望 0.0195，异常时为 0.0098（正好是上一次写入后应有的值）

# 4. 不再写入，等待后查看
sleep 60; usc vol ls         # 异常时仍为 0.0098，不会自己补上

# 5. 清理
usc sbx kill <SANDBOX_ID>
usc vol delete <VOLUME_ID>
```

复现概率：

- 只跑一组时可能不出现。手动间隔较久地单个创建时，往往不复现。
- 在 1 到 2 分钟内连续跑 4 到 5 组，基本必现。最后一次测试中，5 个 volume 的第一次写入在 2 秒内全部异常。

批量复现脚本：

```bash
#!/usr/bin/env bash
# 用 bash 运行（zsh 的数组下标从 1 开始，不兼容）
U=ucloud-sandbox-cli
used() { $U vol ls | awk -v id="$1" -F'|' '$2 ~ id {gsub(/ /,"",$5); print $5}'; }
ts=$(date +%s); ids=(); sbxs=()
for i in 0 1 2 3; do
  n="quota-repro-$ts-$i"
  ids[$i]=$($U vol create "$n" | awk '{print $NF}')
  sbxs[$i]=$($U sbx cr --timeout 600 --mount "$n:/workspace" --detached | awk '{print $NF}')
done
for r in 1 2 3; do
  for i in 0 1 2 3; do
    $U sbx exec "${sbxs[$i]}" "dd if=/dev/urandom of=/workspace/f$r.bin bs=1M count=10 2>/dev/null" >/dev/null
    sleep 2
    echo "$(date +%T) write$r vol-$i sbx=${sbxs[$i]} used=$(used ${ids[$i]}) expect=$(awk "BEGIN{printf \"%.4f\", $r*10/1024}")"
  done
done
for s in "${sbxs[@]}"; do $U sbx kill "$s" >/dev/null 2>&1; done
sleep 5; echo y | $U vol delete "${ids[@]}"
```

## 4. 观测数据

### 4.1 连续创建 4 个 volume，追踪用量变化（18:49 – 18:52）

| 阶段 | 实际数据量 (GiB) | vol-0 | vol-1 | vol-2 | vol-3 |
| --- | --- | --- | --- | --- | --- |
| 第 1 次写入，2 秒后 | 0.0098 | **0** | **0** | **0** | **0** |
| 同一沙箱第 2 次写入，2 秒后 | 0.0195 | **0.0098** | **0** | **0.0098** | **0.0098** |
| 空闲约 60 秒后 | 0.0195 | 0.0195 | **0.0098** | **0.0098** | **0.0098** |
| 空闲约 120 秒后 | 0.0195 | 0.0195 | **0.0098** | **0.0098** | **0.0098** |
| 换新沙箱第 3 次写入，2 秒后 | 0.0293 | **0.0195** | **0.0195** | **0.0195** | **0.0195** |

加粗表示与实际数据量不符。

- 每次写入都让用量更新到"上一次写入后应有的值"，所以用量总是落后一次写入。
- 换一个新沙箱重新挂载后写入，现象相同。
- 只有 vol-0 在空闲期间补上过一次。

相关沙箱 ID：

- 第 1、2 次写入：`skm2m7xrzppbkpqp7gmh6`、`sy83sdj3bj0xl4mjmw16c`、`sxspo9pliljovdemczgb3`、`soh8xb2yltvgzg9hyx7kp`
- 第 3 次写入：`sv9gfwikimgcvpxzekhai`、`ssdncoohzoa1b0kts3fbm`、`s7idi5vc5hz2zremilv5d`、`swd53lkir0k44a04lrxok`

### 4.2 数据本身已写入（18:41 – 18:45）

在一批 used 为 0 的 volume 上，用 content API（`volumecontent.<domain>`）列目录：

```
cli-repro-1796899311-s0  used 0.0  [('test.bin', 10485760)]
cli-repro-1796899357-s5  used 0.0  [('test.bin', 10485760)]
cli-repro-1796899408-s0  used 0.0  [('test.bin', 10485760)]
```

文件存在，大小正确，但 used 一直为 0。dd 之前 sleep 5 秒与否，对结果没有影响。

相关沙箱 ID：`su856inz8h8sxkejurzgq`、`so3cibu94ttvnlhll001d`、`s9nurc5w11bdye4vwu4d3`

### 4.3 沙箱内 NFS 挂载参数对比（18:58 – 19:00）

在沙箱内用 `sudo umount` 卸载，再加上 `noac,lookupcache=none,sync` 重新挂载。生效后的挂载参数里，`acregmin` 等值变为 0。

| volume | 挂载参数 | 第 1 次写入 | 第 2 次写入 | 第 3 次写入 |
| --- | --- | --- | --- | --- |
| vol-0 | 默认 | 正确 | **滞后** | 正确 |
| vol-1 | 新参数 | 正确 | 正确 | 正确 |
| vol-2 | 默认 | **滞后** | **滞后** | **滞后** |
| vol-3 | 新参数 | 正确 | 正确 | **滞后** |

新参数下 2 秒内正确的比例从 2/6 升到 5/6，但仍有滞后，所以不能根治。样本量较小。

相关沙箱 ID：`su13imxa3tyeldt4ij03m`、`syo99qk332k6m2nr3a3l0`、`s4w2u4utl5250ti54nxg8`、`sj5uk8llri0za1p06euvi`

### 4.4 不同的 flush 方式对比（19:04 – 19:06）

5 个 volume 各用一种写入方式，每种写 3 次：

| 写入方式 | 第 1 次 | 第 2 次 | 第 3 次 | 空闲 30 秒后 | kill 沙箱后 |
| --- | --- | --- | --- | --- | --- |
| 只用 dd | 滞后 | 滞后 | 滞后 | 少统计 1 个文件 | 少统计 1 个文件 |
| dd 加 `conv=fsync` | 滞后 | 滞后 | 滞后 | 少统计 1 个文件 | 少统计 1 个文件 |
| dd 后执行 `sync` | 滞后 | 滞后 | 滞后 | 少统计 1 个文件 | 少统计 1 个文件 |
| dd 后执行 `ls -l` | 滞后 | 正确 | 滞后 | 正确 | 正确 |
| 只用 dd（对照组） | 滞后 | 正确 | 正确 | 正确 | 正确 |

- fsync 和 `sync` 都无效。kill 沙箱（NFS 客户端断开）后，用量也没有补上。
- 后两行变正确与写入方式无关：对照组和第一行的写入方式完全相同，看起来是随机的。
- 在已经正确的 volume 上，又做了 stat、读取、新建文件，用量不变。

相关沙箱 ID：`sagmwi1xs1jqolkim49cz`（dd）、`sa6ov2e8dv7g7nus1vmww`（fsync）、`s8ouof28ml3zl7cwxh82u`（sync）、`sms6rttu73dfp5e1siev1`（ls）、`s46dj8wwzgao0cqc5ofzj`（对照）

## 5. 已排除的因素

| 因素 | 结论 | 依据 |
| --- | --- | --- |
| 客户端（SDK 或 CLI） | 排除 | 两者读到的值一致，用 CLI 也能复现 |
| 写入零值数据被压缩或去重 | 排除 | 全部使用 `/dev/urandom` |
| 沙箱刚创建就写入 | 排除 | dd 前 sleep 5 秒，仍然复现 |
| 数据没有写入 | 排除 | content API 能看到文件，大小正确 |
| 沙箱内 fsync 或 sync | 无效 | 见 4.4 |
| 沙箱内 NFS 挂载参数 | 有改善，但不能根治 | 见 4.3 |
| 统计只是较慢、最终会补上 | 排除 | 无后续写入时，2 分钟以上都没有补上 |

## 6. 推测与待确认点

以下都是推测，需要结合服务端源码和日志确认。

1. **NFS proxy 缓存 fd，配合 JuiceFS `-o writeback_cache`**
   - FUSE 内核写回缓存会让脏页留在内核里，直到 close、fsync 或内核回写时，才交给 JuiceFS 并更新元数据中的长度。
   - 如果 NFS proxy 一直开着 fd，并且把 NFS COMMIT 实现为空操作，那么沙箱里的 fsync 和 kill 沙箱都传不到 FUSE 层。这与 4.4 的结果相符。
   - 下一次写入也许会把旧的 fd 挤出缓存并触发 flush，这能解释"总是落后一次写入"。
   - 反面证据：4.2 中 content API 看到的文件大小正确。如果 content API 用的是另一个 JuiceFS 客户端，说明长度已经提交到元数据引擎，这个推测就不成立。
2. **用量统计这一路自身有滞后**
   - 可能是 API 读取用量的时机或缓存有问题，也可能是 JuiceFS 目录统计或配额的刷新只在特定事件时触发，触发时又取到了旧值。
   - "用量只在下一次写入时推进，且正好推进到上一次写入后的值"，更像是在某个事件到来时计算用量，计算又早于本次写入的提交。
3. **`--writeback`**：主要影响数据上传到对象存储的时机，和元数据长度、用量关系较小，嫌疑最低。

## 7. 建议的排查步骤

在复现到滞后时，到对应宿主机上执行：

```bash
# 1. 宿主机挂载点上，被滞后统计的文件大小是否已经正确
stat /var/lib/orchestrator/remote/volume-juicefs/<subdir>/f1.bin

# 2. NFS proxy 是否仍持有该文件的 fd（如果持有，推测 1 成立）
ls -l /proc/$(pgrep -f <nfs-proxy 进程名>)/fd | grep volume-juicefs

# 3. JuiceFS 自己的统计，和 API 返回的 used 对比
juicefs quota get "${JUICEFS_META_URL}" --path /<subdir>   # 如果使用目录配额
juicefs info /var/lib/orchestrator/remote/volume-juicefs/<subdir>
```

判断方法：

- 第 3 步正确、API 偏小：问题在 API 读取用量的方式或缓存。
- 第 1 步正确、第 3 步偏小：问题在 JuiceFS 统计的刷新。
- 第 2 步发现 fd 仍开着：去掉 `-o writeback_cache` 后再按第 3 节复现，对比结果。
- 同时建议查一下 NFS proxy 对 COMMIT 和 close 的处理，以及 API 计算 `usedSizeGiB` 的数据来源和触发时机。
