# 用合成事件复跑 wake/1

在扩展根目录执行 `sh live/run.sh`。首次构建会下载 [alex-sdk](https://github.com/open-alex/alex-sdk)。缓存预热后可用 `GOPROXY=off sh live/run.sh` 离线运行。驱动构建样例，等源和消费者就绪后注入消息。每个绑定有独立临时目录。只在可信本机使用，一源一消费者。不会注册系统服务。

```mermaid
flowchart LR
    T[黑盒驱动] -->|合成投递| S[源进程]
    S -->|提交后投影| P[独立数据根]
    S -->|wake.sock 唤醒| C[测试消费者]
    C -->|watch 或 head| S
    C -->|stdio 单项调用| M[样例插件]
    M -->|读事件或核对账本| P
    C -->|事务| D[宿主 SQLite]
```

|入口|工作方式|
|---|---|
|[source.py](source.py)|驱动在夹具目录启动 `python3 -I -B "$LIVE/source.py" "$DATA_ROOT" "$BINDING"`。仅从测试管道接收 append、offline、online。先提交 journal.json，投影 stream.json，再通知|
|[consumer.py](consumer.py)|同一夹具目录执行 `python3 -I -B "$LIVE/consumer.py" "$PLUGIN"`。读取 policy.json 和 state.db，在订阅、重连或收到信号时拉取。LIVE 和 PLUGIN 指向本目录和构建好的程序，DATA_ROOT 为独立 provider 子目录，均用绝对路径|
|[wire.py](wire.py)|UTF-8 JSON 行、序号和前缀摘要。数字位置和摘要约束只属于这套样例|
|[check.py](check.py)|独立进程驱动，按绑定核对事件、意图、写入与查证结果。可从扩展根目录用 `python3 -I -B live/check.py "$PLUGIN"` 复验现有程序|

首次订阅先保存边界，已有事件只登记已见 ID。断线后自动重连，从持久位置追到当前边界，无需新消息。保持连接时不轮询，最后一次通知丢失须等后续信号或重连。通知不授权。故障批校验失败整批回滚，已有待办也暂停。

策略夹具含 binding、首次登记开关 enroll、请求到证据的 requests 映射，以及[四项能力](../README.md)的独立布尔开关。首次登记后关闭 enroll，进度丢失时停止。只有登记过的 live 请求进入待办，echo 和 backfill 只收件。动作意图先落盘，不确定时只查原键。stop、fault 只模拟进程退出、丢回复、不可查和结果不符。

每条 pass 可查 effects、receipts、jobs、unknown、calls。ready 只表示本轮结束，不能据此判断成功。latency_ms 是本机单调时钟小样本，起点为投影完成即将通知时。未包含真实上游延迟。详见 SDK 的 [wake/1 协议](https://github.com/open-alex/alex-sdk/blob/main/WAKE.md)和[测试向量](https://github.com/open-alex/alex-sdk/blob/main/testdata/wake1.json)。
