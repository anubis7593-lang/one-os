"""V87 MAF client timeout 300s -> 600s (柒批准，探针定性“慢”不是死）。

超时探针（ffbaed7d，2026-12-06）实测：生产同款提示词在 600 秒跑完
（分析员 381 秒，completion 32,768 撞上限）；minimal 300 秒 203.4 秒
成功。吞吐约 86 token/秒；分析员 completion 20k-33k 浮动，对应耗时
230-380 秒——300 秒线切在分布中间，时而够、时而不够。三次续跑超时
3 -> 4 -> 6 笔（第三次续跑 7 次调用 6 次超时，每次恰 5:00），超时预留
uncertain 总额 21 笔 / 1,913,714。v86 删了单轮上限，但调用本身仍总
超时——600 秒够 51,600 个 completion token，覆盖 32,768 上限。

改动（maf.py 两处，缺一处即不完整）：
  (a) 单调用路径内联客户端（原 :310）timeout=300.0 -> 600.0；
  (b) _make_client（原 :992，sequential 路径共用）timeout=300.0 -> 600.0。
不动：健康检查客户端的 timeout=120.0（:95）；max_retries=0（两处）；
重试次数不加；max_tokens 32,768 不降。

代价：真正卡死的调用要等满 600 秒才失败（原来 300 秒）；预留记账
不变（预留额与超时值无关）。

测试不发任何真实模型调用：_make_client 只构造客户端（不联网），
超时值从构造出的 AsyncOpenAI 实例上直接读出；另一处内联客户端
用源码断言覆盖（与锁检查测试同款读 live 源码的做法）。
"""

from pathlib import Path

from src import maf
from src.maf import _make_client


def test_make_client_timeout_is_600():
    # v87: _make_client（sequential 路径）构造出的客户端超时须为 600.0。
    # 构造不联网；超时值从底层的 AsyncOpenAI 实例上读出。
    client = _make_client("openai/gpt-5.3-codex",
                          "https://example.invalid", "k")
    assert client.client.timeout == 600.0


def test_make_client_max_retries_still_zero():
    # v87 只改超时，不改重试策略：max_retries 仍为 0（死中转须干净失败）。
    client = _make_client("openai/gpt-5.3-codex",
                          "https://example.invalid", "k")
    assert client.client.max_retries == 0


def test_maf_execution_timeouts_are_600():
    # v87: 两处执行路径超时均为 600.0，旧 300.0 字面量清零；健康检查
    # 的 120.0 不动。读 live 源码（与锁检查测试同款做法）。
    text = Path(maf.__file__).read_text(encoding="utf-8")
    assert text.count("timeout=300.0") == 0
    assert text.count("timeout=600.0") == 2
    assert text.count("timeout=120.0") == 1
