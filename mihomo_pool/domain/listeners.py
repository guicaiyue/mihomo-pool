"""监听口应答状态的人话说明（M1-2 纯文案）。

`listener_answer`（探测那个口上是谁在应答）是 IO，留在 `mihomo_mgr`；这里只放
判定结果的四个取值与那句给面板/接口看的话——不联网、不取时钟。
"""

LISTENER_OK = "ok"           # 这个口上是本池内核的 mixed listener 在应答
LISTENER_FOREIGN = "foreign"  # 有人在听，但不是我们的监听器（别人的服务占着）
LISTENER_NONE = "none"        # 根本没人听：这条 listener 没建成
LISTENER_UNKNOWN = "unknown"  # 判不了（连上不回话 / 超时），不据此报警


def listen_note(port, state):
    """``listener_state`` 的人话解释（空串 = 没什么要说的）。

    这段文本有两个去处，都不是 Markdown 渲染：面板的 ``title`` 属性（原样显示）与
    「测通」的 toast / 条目的 ``warn_reason``。所以这里不写 ``**加粗**``——那样只会
    在 tooltip 里看见两个星号。
    """
    if state == LISTENER_NONE:
        return ("端口 %d 上没有任何进程在监听：内核这次没建成这条 listener"
                "（这个口在启动那一刻被别人占了，或内核还没加载完）。"
                "看 runtime/mihomo.log 里的 `listen err`；点面板的「重载」重建 listener，"
                "或把这条条目换个端口" % port)
    if state == LISTENER_FOREIGN:
        return ("端口 %d 上是别人的服务在应答（回话不是本池内核的 SOCKS5 握手）："
                "内核这条 listener 没建成，配置却已经收下了。"
                "先停掉占着这个口的服务，再点面板的「重载」重建 listener；"
                "或给这条条目换个端口——"
                "现在连到 %d 的不是本池的出口" % (port, port))
    if state == LISTENER_UNKNOWN:
        return ("端口 %d 没问清是谁在应答（超时或回复不认识）：可能正赶上内核重建 "
                "listener；一直这样说明这个口上不是本池内核" % port)
    return ""
