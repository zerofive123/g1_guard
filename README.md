# G1 Guard：G1 闸机警卫

一个 MCP 服务，跑在 G1 的 PC2 上，让宇树 G1 当闸机警卫。

- 有人被闸机拒绝时：G1 说"请稍等"，走到该闸机前，一边播警告一边双臂交叉，6 秒后放下手臂；
- 闸机解除后：G1 走回警戒点；
- 平时还能做挥手、握手、比心等自带手势。

## 连接

- 地址：`http://<PC2 的 IP>:8095/mcp`，传输方式是 MCP Streamable HTTP
- 认证：请求头 `Authorization: Bearer <令牌>`

不连机器人、在自己电脑上演练：

```bash
uv sync
uv run python app/guard_main.py      # http://127.0.0.1:8095/mcp，不需要令牌
```

## 标准流程

```
wait_for_gate_event ──► null           ──► 再调一次
                    ──► denied_access  ──► respond_to_denied_access(event.waypoint)
                    ──► cleared        ──► return_to_guard()
```

LangGraph 示例（`langchain-mcp-adapters`）：

```python
import asyncio, json
from langchain_mcp_adapters.client import MultiServerMCPClient

async def main():
    client = MultiServerMCPClient({"g1": {"transport": "streamable_http", "url": "http://<PC2 的 IP>:8095/mcp",
                                          "headers": {"Authorization": "Bearer <令牌>"}}})
    tools = {tool.name: tool for tool in await client.get_tools()}

    async def call(name, args):
        answer = await tools[name].ainvoke(args)
        return json.loads(answer if isinstance(answer, str) else answer[0]["text"])

    while True:
        event = (await call("wait_for_gate_event", {"timeout_seconds": 30}))["event"]
        if event is None:
            continue
        if event["type"] == "denied_access":
            await call("respond_to_denied_access", {"waypoint": event["waypoint"]})
        else:
            await call("return_to_guard", {})

asyncio.run(main())
```

- 走路的调用要几十秒才返回，客户端超时设 300 秒以上。
- 只能有一个地方调 `wait_for_gate_event`，否则会抢同一个事件。

## 工具

| 工具 | 参数 | 作用 |
|---|---|---|
| `wait_for_gate_event` | `timeout_seconds`（默认 30） | 等下一个闸机事件，超时返回 `{"event": null}` |
| `respond_to_denied_access` | `waypoint` | 整套响应：说"请稍等"、走过去、播警告并做手势 |
| `return_to_guard` | 无 | 放下手臂，走回警戒点 |
| `perform_gesture` | `gesture` | 做一个手势（见下表），走路时会被拒绝 |
| `release_arms` | 无 | 放下手臂，随时可以调 |
| `speak_warning` | `languages`（可选） | 播放警告 |
| `go_to_waypoint` | `waypoint` | 走到某个点位 |
| `stop_robot` | 无 | 立刻停止走路和说话（不是急停，急停用遥控器） |
| `get_status` | 无 | G1 在哪、在做什么 |
| `list_waypoints` | 无 | 所有点位 |

参数都是枚举，只能传名字。违反规则的调用（比如走路时做手势）会返回工具错误，并附上原因。

## 手势

| `gesture` | 动作 | `gesture` | 动作 |
|---|---|---|---|
| `refusal` | 双臂交叉，表示拒绝 | `two_hand_kiss` | 双手飞吻 |
| `face_wave` | 挥手 | `left_kiss` / `right_kiss` | 左手 / 右手飞吻 |
| `high_wave` | 举过头顶挥手 | `right_hand_on_heart` | 右手放在胸口 |
| `shake_hand` | 握手 | `hands_up` | 双手举起 |
| `high_five` | 击掌 | `right_hand_up` | 右手举起 |
| `clap` | 拍手 | `left_hand_win` / `right_hand_win` | 举起左拳 / 右拳庆祝 |
| `hug` | 张开双臂拥抱 | `both_hands_win` | 举起双拳庆祝 |
| `heart` / `right_heart` | 双臂比心 / 右手比心 | `ultraman_ray` | 奥特曼光线 |

有些手势会一直保持，做完后调一次 `release_arms` 把手臂放下。

## 模拟闸机事件

```bash
curl -X POST http://<地址>:8095/api/gate/events -H "Authorization: Bearer <令牌>" \
     -H "Content-Type: application/json" -d '{"type":"denied_access","gate_id":"1"}'
```

解除时把 `type` 换成 `cleared`。
