"""I2S 往返属性测试（矩阵 IS 随机轴，docs/60-testing.md）。"""

import random

from decodehub.decode.protocols.i2s.decode import I2sDecodeNode
from decodehub.decode.protocols.i2s.encode import encode_i2s


def _params(**overrides):
    params = {name: decl.default for name, decl in I2sDecodeNode.PARAMS.items()}
    params.update(overrides)
    return params


def run_i2s(wave, **overrides):
    return I2sDecodeNode().run({"in": wave}, _params(**overrides))["out"]


def words(events):
    return [e for e in events if e.kind == "i2s.word"]


def test_is_random_matrix_roundtrip():
    """decode(encode(x)) == x：i2s/lj/rj × sck 250k/1M/4M 全交叉（9 组）×
    词宽 8–24 × 槽宽边界（i2s 词+1、lj/rj 同宽）与宽槽 × 填充图案
    （0 / 满 1 / 随机）。标准格式延迟位与槽尾填充不携带信息，编码侧置 0、
    解码侧只取数据位。"""
    rates = (250e3, 1e6, 4e6)
    for i in range(9):
        fmt = ("i2s", "lj", "rj")[i % 3]
        sck_hz = rates[i // 3]
        rng = random.Random(100 + i)
        word_bits = rng.choice([8, 12, 16, 20, 24])
        pads = (1, 4, 8) if fmt == "i2s" else (0, 4, 8)   # 按 rate 组轮转：边界值必现
        slot_bits = word_bits + pads[i // 3]
        full = (1 << word_bits) - 1
        data = [rng.choice([0, full, rng.getrandbits(word_bits),
                            rng.getrandbits(word_bits)]) for _ in range(10)]
        wave = encode_i2s(data, sck_hz=sck_hz, word_bits=word_bits,
                          slot_bits=slot_bits, format=fmt)
        evs = run_i2s(wave, format=fmt, word_bits=word_bits)
        ws = words(evs)
        assert len(ws) == len(data)
        assert [(w.left, w.value) for w in ws] == \
            [(j % 2 == 0, v) for j, v in enumerate(data)]
        assert all(w.word_bits == word_bits and w.slot_bits == slot_bits for w in ws)
        assert all(e.kind != "i2s.warn" for e in evs)


def test_is_auto_word_bits_roundtrip():
    """word_bits=0 自动：i2s 取槽-1 位、lj 取全槽，往返一致。"""
    data = [0x1AB, 0x2CD, 0x345, 0x067]
    wave = encode_i2s(data, sck_hz=1e6, word_bits=11, slot_bits=12, format="i2s")
    ws = words(run_i2s(wave, format="i2s", word_bits=0))
    assert all(w.word_bits == 11 for w in ws)
    assert [w.value for w in ws] == data
    wave_lj = encode_i2s(data, sck_hz=1e6, word_bits=12, slot_bits=12, format="lj")
    ws_lj = words(run_i2s(wave_lj, format="lj", word_bits=0))
    assert all(w.word_bits == 12 for w in ws_lj)
    assert [w.value for w in ws_lj] == data
