# 60 · 测试策略

> 状态：已定案 · 测试金字塔：单元 → 属性（合成往返）→ 集成（真实样本）→ MCP 冒烟

## 分层

| 层 | 位置 | 内容 | 依赖 |
|---|---|---|---|
| 单元 | `tests/unit/` | 内核操作（select/level_at/压缩往返）、嗅探规则表、各适配器、图验证五规则、求值缓存/部分求值 | 仅 `shared/acquisition/decode`，无 IO（样本在 `tests/data/`） |
| 属性 | `tests/property/` | 合成→解码往返矩阵（下表）；`hypothesis` 风格由自写随机循环实现（少依赖） | `decode/synth.py` |
| 集成 | `tests/integration/` | 真实样本全链路：kingst CSV/bin/kvdat → Capture → （KV/BIN 位流一致性比对）；demo 场景端到端 | `tests/data/` 真实文件副本 |
| MCP | `tests/mcp/` | in-memory client-server 会话：初始化能力宣告、阶段过滤（6/11/20）、lock 后 list_changed、门禁错误、READY 全工具走通含 ImageContent | `mcp.shared.memory` |

## 往返测试矩阵（属性层）

生成器轴：随机字节流（含 0x00/0xFF 边界值）、baud ∈ {9600, 115200, 1M, 3M}、数据位 5–9、校验 N/O/E、停止 1/1.5/2、抖动 ≤0.2 UI、漂移 ≤2%、噪声（模拟路径）。

| # | 用例 | 断言 |
|---|---|---|
| U1 | 8N1 往返 × baud 矩阵 | 字节零误差；帧数一致 |
| U2 | 数据位 5/6/7/9（9bit 值 >0xFF） | 零误差 |
| U3 | 奇偶 O/E；注入校验错（翻转校验位） | 正确解码 + `parity` 错误事件 |
| U4 | 停止 1.5/2；注入 framing（拉低停止位） | framing 错误事件 |
| U5 | BREAK（低 ≥ 整帧） | break 事件 + 后续恢复 |
| U6 | 背靠背帧（无空闲隙） | 全部解出 |
| U7 | 反相线 + MSB 先 | 零误差（参数正确时） |
| U8 | auto-baud vs 真实 baud | 估计误差 ≤2%；解码零误差 |
| U9 | 抖动/漂移/噪声扫描 | 容差内零误差 |
| U10 | 模拟路径（analogify + slicer） | 零误差；阈值回写 meta |
| I1 | 写传输（逐字节 ACK）× 100k/400k | 地址/数据/ACK 全对 |
| I2 | 读传输 + 末字节 NACK | NACK 正确标记 |
| I3 | 重复 START | repeat-start 事件；传输不误闭合 |
| I4 | 10-bit 地址 | 地址重组正确 |
| I5 | 时钟拉伸 5ms | 解码不受影响（可选 WARN） |
| I6 | 总线空闲违例 + 字节中 SDA 抖动 | WARN 事件，不断流 |
| S1–S4 | CPOL/CPHA 四模式同一词 | 四模式解码一致 |
| S5 | 单词 CS vs 多词突发 | transfer.words 有序完整 |
| S6 | 词长 1–32 bit × MSB/LSB | 零误差 |
| S7 | 缺 CS / 缺 MISO | 降级模式 + WARN |
| S8 | 词中 CS 翻转 | cs-midword WARN + 词复位 |
| C1–C6 | I3C SDR、legacy I2C、奇校验/T-bit、CCC、DAA、HDR/ambiguity | 语义正确；不支持模式明确事件化；坏帧可恢复 |
| A1–A5 | AVSBus controller/target、命令字段、CRC-3、状态、截断/重同步 | 32-clock 帧语义与参考 CRC 一致；错误不中断后续帧 |
| W1 | DP 读 / AP 写字段与数据；背靠背零 idle 包 | 46-clock 包语义（8 请求 + turnaround + 3 ACK + 33 数据）逐字段零误差 |
| W2 | WAIT / FAULT / 非法 ACK 码型 | ack/wait/fault/ack-invalid 事件化；data 为空；不中断后续包 |
| W3 | line reset（SWDIO 连续高 >50 时钟，默认阈值 51）插入与恢复 | swd.reset 事件一次/游程；复位后包正常解出；全 1 数据流量不误触发 |
| W4 | 请求/数据校验位错注入（偶约定，IHI0031 B4.2.2；读/写各向） | req-parity / data-parity 错误字段；数值照常解出；解码不中断 |
| W5 | 采集尾截断（数据相中途）；非法请求帧（stop=1） | truncated / req-framing 事件；坏帧后重同步恢复 |
| W6 | 下降沿采样（sample_edge=falling） | 与上升沿解出一致 |
| W7 | 通道配置错误（不存在/单通道） | 构建期 ValueError（配置错误 fail fast） |
| W8 | 随机包矩阵 ×40（DP/AP×读/写×全地址×0/0xFFFFFFFF/随机数）× idle 0/2/5 | decode(encode(x))==x 零误差 |
| W9 | freq ∈ {100k, 1M, 10M} | 零误差（位速率透明） |
| W10 | 随机位置插入 line reset ×3；ACK 码型混合序列 | 复位可恢复、后续包零误差；wait/fault/ack-invalid/ok 混合正确 |
| W11 | JTAG→SWD 附着序列（TAP 复位 51/60 时钟 + 0xE79E）；裸魔数；附着序列与 reset/wait 穿插 | 序列识别为 swd.jtag_to_swd 事件且零 req-framing 误报；无前导高游程的裸魔数仍告警；后续包零误差 |
| W12 | 真实采集回归（可选样本，`DECODEHUB_SWD_REAL_KVDAT`）：la_v5_check1.kvdat 7 个 transfer | 偶约定（IHI0031 B4.2.2）下 req-parity=0；data-parity 恰 1 个（末次读 0x12345678 线上校验位错）；7 包 ack 全 ok、数据值不变 |
| CA1 | std 数据帧字段往返 × baud {125k, 500k, 1M} | ID/RTR/DLC/数据/ACK 零误差（硬同步采样对位速率透明） |
| CA2 | 扩展帧 29 位 ID（0x00000000 / 0x1FFFFFFF / 常规） | SRR/IDE/扩展 ID 重组正确 |
| CA3 | 远程帧（RTR=1，DLC=8 无数据段） | remote 标注、data_bytes 恒空、CRC 照常校验 |
| CA4 | 背靠背 3 帧（帧间隔仅 3 位） | 全部解出零误差 |
| CA5 | 填充密集帧（ID 0x000、0x00/0xFF 数据）去填充；stuff_error 注入 | 去填充零误差；6 连同 → stuff 帧作废事件 + 下一帧重同步恢复 |
| CA6 | crc_error / acked=False 注入 | crc（数值照常解出）/ no-ack 错误字段；不中断码流 |
| CA7 | FD 帧（FDF 隐性）+ 后续经典帧混合 | FD 真实解析（fd/brs 字段、零误差）；经典帧不受影响；无告警事件 |
| CA8 | 采集数据相中途截断；发端钟差 ±2%（drift_ppm=20000） | truncated 事件（ID 已解出）；硬同步吸收钟差零误差 |
| CA9 | 反相探头（全波形取反 + invert=True） | 与基线解码一致 |
| CA10 | 独立锚点：手写位流+长除 CRC+手写 ISO 填充（CRC 末 5 连同 → 定界符前填充位）；帧中段起采恢复 | 布局/填充/CRC 不依赖编码器自证；定界符前填充位正确消费；垃圾帧诚实标注、空闲边界后帧恢复 |
| CF1 | FD 标准帧 BRS=0（全帧仲裁速率） | fd=True/brs=False、字段与数据零误差 |
| CF2 | FD 扩展帧 + BRS=1 双速率（500k/2M） | fd/brs/esi 字段、29 位 ID、12 字节数据零误差（SSP 速率切换透明） |
| CF3 | DLC 9–15 映射（12/16/20/24/32/64 字节） | 载荷长度照映射；CRC-17（≤16B）/CRC-21（≥20B）随载荷自动切换且校验成立 |
| CF4 | 填充密集 FD 帧（ID 0x000 + 0x00/0xFF 数据，含数据末 5 连同尾随填充位） | 去填充零误差；SBC 计数校验成立 |
| CF5 | sbc_error 注入（翻转格雷码位） | sbc 错误字段；CRC 域不含 SBC → crc_ok 仍成立；数值照常解出 |
| CF6 | FD 帧 crc_error / acked=False 注入 | crc（数值照常解出）/ no-ack 错误字段；不中断码流 |
| CF7 | FD BRS=1 × 发端钟差 ±2% × 双速率 4 倍差 | 硬同步 + SSP 切换吸收钟差，零误差 |
| CF8 | FD 帧 CRC 域中途截断 | truncated + crc_ok=False（ID 已解出） |
| CF9 | 独立锚点：手写 FD 位流——手工填充、SBC 格雷码+偶校验、长除 CRC-17（覆盖含填充位线码流）、固定填充（每 4 位+末位后）、双速率 NRZ 造波（双载荷：含数据末 5 连同尾随填充位） | FD 布局/SBC/CRC 覆盖域/固定填充/速率切换/尾随填充位计入均不依赖编码器自证 |
| CF10 | FD 帧 stuff_error 注入（BRS 数据相作废）+ 后续经典帧 | stuff 帧作废事件；reset_rate 回仲裁位时间；后续帧零误差恢复 |
| IS1 | 标准 I2S（WS 领先 MSB 一拍）16 词/32 槽立体声往返 | 左右声道归属与采样值零误差；槽宽/词宽字段正确 |
| IS2 | 槽宽 24 / 词 16（延迟位 + 槽尾填充） | 取延迟后前 16 位，零误差 |
| IS3 | LJ（无延迟）/ RJ（LSB 对槽末）变体往返 | 两种对齐均零误差 |
| IS4 | word_bits=0 自动（i2s 取槽-1、lj 取全槽） | 自动位宽与采样值一致 |
| IS5 | 独立锚点：手工逐沿构造三通道波形（WS 领先一拍、SD 下降沿切换、上升沿采样） | 延迟语义/声道归属/槽宽不依赖编码器自证 |
| IS6 | WS 极性反相变体全往返（编码/解码同用反相参数）；同波形按缺省极性解读 | 声道归属照常正确且无告警；缺省极性下声道互换 |
| IS7 | word_bits 超槽（form，可用位照常解出）；空槽（恰一条 sck-stall 告警）；编码器槽宽契约拒绝 | form 标注 + MSB 对齐数值；sck-stall 告警；ValueError |
| IS8 | 采集尾截去槽尾（音频流常态） | 完整槽照常解出（含尾槽短词零误差），零错误标注 |
| IS-随机 | 属性往返：i2s/lj/rj × sck 250k/1M/4M 全交叉 × 词宽 8–24 × 槽宽边界 × 填充图案 | decode(encode(x))==x 零误差、无告警 |
| JT1 | 独立锚点：手写 TMS/TDI/TDO 位序列（5×TMS=1 复位 + 4 位 IR 扫描，时序对齐 Capture 期末沿装载），不经 encode.py | TAP 走表/装载时序/LSB 先行组装正确；reset 与 ir_scan 各一次且零误差 |
| JT2 | Pause→Exit2→Shift 暂停续移；复位打断开放扫描 | 暂停分割的扫描合并为一个事件（位流完整）；被打断扫描静默丢弃、无告警 |
| JT3 | IR/DR × 位长 {1,2,3,4,7,8,16,32} × 边界值矩阵；带/不带 TDO 通道 | tdi/tdo 逐位往返零误差；无 TDO 通道时 tdo=None 降级 |
| JT4 | 3 次复位穿插扫描 | jtag.reset 每次 TLR 进入一次；复位后扫描零误差恢复 |
| JT5 | TDO 通道缺席（3 通道采集） | tdo/tdo_bits=None；IR/DR 解码不受影响 |
| JT6 | 采集尾移位中途截断 | jtag.warn truncated（已收位数入 label）；前序完整扫描不受影响 |
| JT7 | 采集自扫描中段开始 | 首扫描误归属（诚实降级）；5×TMS=1 后解码状态收敛，后续扫描零误差（行为钉死） |
| JT8 | 零位移扫描（Capture→Exit1）；背靠背扫描零空闲 | length=0 照常成事件；全部解出零误差 |
| JT9 | 通道配置错误（不存在/TCK-TMS-TDI 或 TDO 共用通道） | 构建期 ValueError（fail fast） |
| JT10 | 随机 TAP 操作矩阵 ×40（reset/idle/IR/DR 混合 × 随机位长/数据/TDO） | decode(encode(x))==x 零误差；TDO 通道存在时未指明扫描照实采到上拉 1 |
| JT11 | freq ∈ {100k, 1M, 10M} | 零误差（TCK 速率透明） |
| JT12 | 10 组背靠背扫描 + 复位，事件全局有序 | 事件按 (t_start, t_end) 有序；全部零误差 |
| SD1 | 规范 §4.5 CRC7 三条示例位串（CMD0/CMD17/CMD17 响应，40 位保护域） | crc7 与规范公布值逐位一致（独立于编码器的锚点） |
| SD2 | §4.5 示例整帧手工波形（不经 encode.py）CMD0/CMD17/R1 | 帧结构（start/tx/index/arg/CRC7/end）逐字段零误差 |
| SD3 | 命令矩阵 ×20 索引（0..63 全代表）× 边界参数 | 命令 index/arg/crc_ok 往返零误差 |
| SD4 | R1/R3/R4/R5/R6/R7 按前导命令上下文分类；RCA/flags 语义字段提取；无上下文形态降级（索引 63→r3） | rtype 序列正确；rca/flags 提取一致；R3/R4 crc_ok=None |
| SD5 | R2 136 位载荷往返（120 位 CID/CSD 内容 + 边界全 1）+ crc_error 注入 | payload 逐位一致；crc_ok False + crc 错误字段；不中断 |
| SD6 | 命令/响应 CRC 错注入 | crc_ok=False、errors=["crc"]、数值照常解出、后续帧零误差 |
| SD7 | R3/R4 的 CRC 位为保留 `111111` | crc_ok=None 且零误报 |
| SD8 | 采集尾截断；帧中段起采 | truncated 事件；一次 framing + 滑窗重锁，后续帧干净恢复 |
| SD9 | 下降沿采样等价；通道配置错误（不存在/同通道/单通道） | 解码一致；构建期 ValueError（fail fast） |
| SD10 | 随机对话矩阵 ×40 对（全响应类型 × 随机参数/payload）× NCR {2,4,8} | decode(encode(x))==x 零误差；事件全局时间有序 |
| SD11 | freq ∈ {100k, 1M, 25M} × drift_ppm {0, 500} | 零误差（位速率/钟漂透明） |
| SD12 | 空闲段穿插（30/12/44 时钟）+ 帧间 NCR=2 | 空闲不产生事件；顺序正确 |
| EM1 | CRC7/CRC16 锚定向（CMD0 → 0x4A/线上 0x95；"123456789" → 0x31C3） | 独立于编码器的权威向量成立 |
| EM2 | 命令/短响应字段往返（含 R3 索引位 63）；R1b 后 DAT0 忙事件 | 索引/参数/状态字零误差；busy.clocks ≥ 阈值 |
| EM3 | R2 长响应（136 位）：data_bytes = 128 位寄存器内容 | MSB 先行字节序重组正确；线 CRC 不作主张 |
| EM4 | 数据块布局锚定：位 i → DAT[i mod w] 线、i//w 号时钟 | LSB 先行跨线分发逐位正确 |
| EM5 | 1/4/8 位读块往返 ×512B | 字节零误差；width/direction 语义正确 |
| EM6 | 写块 + 状态 token（ok/crc/wrerr）+ accepted 后忙 | token 语义化；wr-error 错误字段；忙只随 accepted |
| EM7 | 命令/响应 CRC 注入；end 位 form 注入 | crc/form 字段、数值照常解出、码流不断 |
| EM8 | DAT0 CRC16 翻转注入 | 数据照常解出 + crc 错误字段 |
| EM9 | CMD18 三块背靠背 + CMD12 收尾 | 三块 block_no 有序全解出；CMD12 后停 |
| EM10 | 命令帧/数据块中途截断 | warn / data+truncated；部分字节保留 |
| EM11 | 配置错误（CMD 缺失/DAT 非连续/通道复用）；无 DAT 纯命令模式 | 构建期 ValueError；纯命令模式无数据事件 |
| EM12 | 采样沿反选；位速率 {100k,1M,10M} 透明；busy 阈值过滤；CMD6 access 细化 | 语义一致；零误差；阈值下不报忙 |
| EM13 | 随机事务矩阵 ×{1,4,8} 位 × idle {0,2,5}：帧/块/忙全量往返 | decode(encode(x))==x 零误差；忙次数与时长吻合 |
| EM14 | 混合 R2+读写+多块写+R1b 序列 × freq 矩阵 | 寄存器/块字节/忙时长零误差；无告警 |
| EM15 | 逐帧独立 CRC 注入混合码流 | 错误字段诚实标注、数值全解出、解码不中断 |
| EM16 | 同一序列 1/4/8 位解出语义一致 | 帧/块/状态跨宽度一致 |
| O1 | CRC-8 Dallas 锚点（"123456789"→0xA1；Maxim AN27 例 02 1C B8 01 00 00 00→0xA2；独立长除交叉验证） | 双文献锚点成立；随机位流两实现一致 |
| O2 | 通道配置错误（不存在/空采集）、非法 payload 项 | 构建期 ValueError（fail fast）；空闲线零事件 |
| O3 | 毛刺低脉冲（<min_low_s）穿插 | 忽略不计槽，解码零影响 |
| O4 | 两段事务拼接大空闲（>gap_s） | 各自解出；无字节粘连 |
| O5 | 复位打断半字节 | 半字节静默丢弃；无半截事件 |
| O6 | 采集尾半字节 / ROM 位流中途截断 | truncated 事件；前序完整字节保留 |
| O7 | PARAMS doc 完备 | 全参数带 doc（能力目录派生） |
| O8 | reset+Match ROM+随机数据 ×标准/overdrive | 字节/ROM/family/serial 零误差；事件全局有序 |
| O9 | reset=False 无复位流 | 无复位事件；字节照常解出 |
| O10 | 边界字节 0x00/0xFF/0x55/0xAA 单字节事务 | 零误差 |
| O11 | Read ROM：0x33 + 从机 8 字节 | byte direction=read、ROM 零误差、无 crc |
| O12 | Search ROM：0xF0 + 192 位三元组流 | direction=search、bits=192、逐 3 位恢复 ROM 零误差、三元组自洽 |
| O13 | presence=False 注入 | no_presence 错误字段；后续字节照常解出（不中断） |
| O14 | ROM CRC 位注入 | crc 错误字段、family/serial 照常解出、后续字节不受影响 |
| O15 | jitter ≤0.05 UI / drift ≤2000ppm ×标准/overdrive 扫描 | 容差内零误差 |
| O16 | 模拟路径（analogify 1MHz + slicer） | 零误差（摆率+噪声） |
| L1 | baud 矩阵 {9600, 10400, 19200, 115200} 往返 | id/data/PID/checksum 零误差、零告警 |
| L2 | checksum 三模式 classic/enhanced/auto × 诊断/非诊断 ID | enhanced 字段与校验判定一致；auto：0x3C/0x3D→classic、其余 enhanced |
| L3 | 数据长 1–8 全覆盖（0x00/0x55/0xAA/0xFF 边界字节） | data/checksum 零误差；label 十六进制完整 |
| L4 | 诊断帧 0x3C/0x3D（PID 锚定 0x3C/0x7D）auto 模式 | classic 校验判定、零误差 |
| L5 | 随机矩阵 ×40（随机 ID/长度/字节 × baud × idle 0/2/5，固定种子） | decode(encode(x))==x 零误差；事件全局时间有序；to_dict 过 schema |
| L6 | 抖动/漂移扫描 jitter {0.05,0.15} × drift {0,±20000}ppm | 逐字节重锚吸收恒定钟差，零误差 |
| L7 | parity_error 注入（PID 校验位翻转） | parity 错误字段、id/data 照常解出、码流不断 |
| L8 | checksum_error 注入（校验和字节取反） | checksum 错误字段、数值照常解出 |
| L9 | 短 break（8 位 < 阈值）单帧与三帧插入 | 不识别为帧头（无 break/frame 事件）；前后好帧零误差恢复 |
| L10 | 混合序列 [好帧, parity 坏帧, checksum 坏帧, 好帧] | 坏帧错误字段化、前后帧零误差、break 事件逐帧对齐 |
| L11 | 模拟路径（analogify + slicer，9600 baud） | 零误差 |
| L12 | 反相线（编码 invert，解码未声明/声明） | 未声明诚实拒绝；声明后零误差 |
| M1 | CL22 读/写 × PHY/REG 边界 0x00/0x1F × data 边界 0x0000/0xFFFF/0x55AA × preamble {4,32,64} × idle {0,3}；无 preamble（min_preamble_bits=0）背靠背 | 字段（op/地址/data/preamble_len/ta）逐项零误差；帧间空闲并入下一帧 preamble 游程精确计数 |
| M2 | CL45 address+read / address+write / postread 序列 × read_values 按序展开 × preamble {0,32} | address 与数据帧各自成事件（op 区分）；PRTAD/DEVAD/data/ta 零误差 |
| M3 | 随机事务矩阵 ×40（读/写 × 随机地址/数据含边界值）× freq {100k,1M,10M} | decode(encode(x))==x 零误差（位速率透明） |
| M4 | jitter_ui {0.05,0.1,0.2} 扫描 | 容差内零误差 |
| M5 | ST 位损坏（强制 c22 单例 + 随机属性矩阵）、OP 非法注入、写帧 TA 损坏 | st/op/ta 错误事件化；损坏帧本身不解出；好帧按序零误差恢复 |
| M6 | 采集尾截断（DATA/ADDR/ST 相） | transfer+truncated（data=None）/ warn+truncated |
| M7 | 通道配置错误（不存在/同通道/单通道） | 构建期 ValueError（fail fast） |
| M8 | 独立锚点：手工逐沿构造 CL22 读帧（不经 encode.py） | 帧布局/MSB 先行/读 TA Z 跳过语义不依赖编码器自证 |
| M9 | auto 模式 ST 损坏误路由；强制 clause 拒绝异 clause 码流 | 误路由为等长 c45 帧一次、下一帧 preamble 重锚（行为钉死）；异 clause 码流全部 st 告警、零干净 transfer |
| M10 | 无 preamble 背靠背（min_preamble_bits=0）；短 preamble 低于阈值 | 零误差 / 诚实不解出该帧 |
| M11 | 事件全局有序；to_dict() schema 校验；能力目录派生 | 排序成立；schema 通过；protocol_catalog 派生 roles/params/needs/hint |
| WS1 | 时序两档（800kHz 0.35/0.7/1.25µs、400kHz 族 1.25/2.5/3.75µs）× grb/rgb × 24/32 位全交叉 | 像素 r/g/b/w 与 value 零误差；恰一次 reset |
| WS2 | 像素数 1–8 × 边界色 0x000000/0xFFFFFF/0x55AA55 | 像素值与 index 连续零误差 |
| WS3 | 随机像素 ×24 组（固定种子，时序/字节序/位宽/数量全随机，含边界色） | decode(encode(x))==x 零误差、零告警 |
| WS4 | reset 分隔双链拼接 | reset 恰 2 次（链间+链尾）；链内 index 归零；像素不断流 |
| WS5 | 无锁存链尾（reset=False）；采集尾像素组中段截断 | 无 reset 事件；truncated 事件 + 前序像素完整 |
| WS6 | jitter_s 把 0 位高宽推入死区（+200ns 越阈值对照） | ambiguous_bit 字段、数值照常解出/按阈值如实误判；解码不中断 |
| WS7 | 模拟路径：analogify（50MHz 干净 / 10MHz 劣化 / 25MHz+摆率）→ SlicerNode → 解码 | 与数字路径像素一致；干净档零误报，劣化档错误 ⊆ {ambiguous_bit} |
| WS8（unit） | 手写逐沿锚点波形（不经 encode.py）：GRB 单像素/rgb 重映射/GRBW 32 位 | 字节序/MSB 位序/W 通道不依赖编码器自证 |
| WS9（unit） | 配置错误（通道不存在/非法位宽/非法 order/jitter 越界/位周期矛盾） | 构建期 ValueError（fail fast） |
| WS10 | 双链事件全局有序；to_dict() schema 校验 | t_start 有序；kind/字段/错误码全部通过发布契约 |
| USB1 | fs token 矩阵（IN/OUT/SETUP × addr 边界 0x00/0x7F × endp 0/15） | kind/pid/addr/endp 零误差、crc5 成立 |
| USB2 | ls 全类型往返（J=D− 高）；ls 波形按 fs（及反向）解码 | 字段零误差；速率错配诚实解出空集（标称 0.5–2× 界定） |
| USB3 | data 长度 0/8/64/1023 × DATA0/1/2/MDATA × 全 0x00/0xFF 载荷 | 字节零误差、crc16 成立、无告警 |
| USB4 | SOF 帧号 0/1/2047 | frame 零误差、crc5 成立 |
| USB5 | 随机混合矩阵 ×40（全包型 × 0x00/0xFF 边界字节）× idle 0/2/5 × drift ±2% | decode(encode(x))==x 零误差；事件全局有序；无告警 |
| USB6 | stuff_error 注入（0x7F 载荷：首个填充位后随 1） | bitstuff 字段；违规位保留 → 载荷原样恢复且 CRC 仍成立；前后包零误差 |
| USB7 | corrupt_crc = crc5 / crc16 注入 | crc5/crc16 字段、字段/字节照常解出、其余包不受影响 |
| USB8 | PID 反码损坏（pid_error） | pid 字段、按 nibble 照常分类、后续包正常 |
| USB9 | no_eop 注入（NAK 末位 K 缺 SE0） | no_eop 字段；冒犯沿不消费，后续包零误差恢复 |
| USB10 | 采集尾截断（token 域中段 / data 负载中段） | truncated 事件（token 为 warn；data 残包保留完整字节、crc_ok=False） |
| USB11 | 模拟路径（analogify ×2 + SlicerNode，16× 过采样） | 零误差 |
| SE1 | tick 档 {1.5µs, 3µs, 10µs} × 随机帧 × 边界数据 | decode(encode(x))==x 零误差、零告警（tick 速率透明） |
| SE2 | 数据边界 0x000000/0xFFFFFF/0x555555/0xAAAAAA × status 0–15 全扫 | status/data 零误差 |
| SE3 | 随机帧 ×40（固定种子，边界混入） | 零误差；事件全局时间有序 |
| SE4 | jitter_ticks {0.05, 0.15} × drift_ppm {0, 500, 5000} | sync 逐帧校准吸收钟差，零误差 |
| SE5 | pause 有/无 × require_pause 有/无 | pause 字段正确；无 pause+要求 → 每帧 no_pause 字段、数值照常解出 |
| SE6 | 间隔改 30 tick 注入 | invalid_nibble 帧作废（sent.warn）；后续帧重同步零误差恢复 |
| SE7 | crc_error 注入 | crc 字段+crc_ok=False、status/data 照常解出；不中断码流 |
| SE8 | 背靠背 + pause 有无交替 | 全部解出零误差；pause 归属逐帧正确 |
| SE9 | 模拟路径（analogify+Slicer，5MHz/摆率/噪声） | 零误差（切割保留下降沿） |
| SE10 | 采集尾截断（第 2 帧数据段中途） | truncated 告警；前序帧完整；已解出 nibble 照常发出 |
| E1 | 采集尾截断 | truncated 事件 + 前序完整 |
| A429 | 往返矩阵：速率 {100k, 12.5k} × auto/显式 × 随机 label/data × SDI/SSM 边界（0/3）× gap {4,5,8} 位 × 抖动 0.1UI/间隔抖动 0.3 位；恰 4 位 gap 干净 vs 3 位欠间隔告警不断流；min_gap_bits 语义（同波形阈值 2/4/6）；parity 注入（int/list，数值照常解出、后续字干净）；抖动/钟漂扫描（±0.2UI × ≤2000ppm）；连续 24 字流有序；采集尾截断（truncated + parity_ok=False）；混两档速率（speed-mixed 告警、快档照常、慢档诚实降级）；线对双高注入（invalid-level，字不受影响）；手写线上位序锚点（label 205o MSB 先行 + LSB 先行字段 + 全 0 字 P=1，不经 encode.py）；fmt 三态注释只改呈现；模拟路径（analogify+slicer 差分对逐线切片）零误差；to_dict 过 schema；通道配置错误 fail fast | decode(encode(x))==x 零误差零告警；错误即字段解码不中断（ADR-004）；事件全局时间有序；构建期 ValueError |
| G1 | 图级：环/类型失配/缺输入/未知参数 | 构建期拒绝（异常消息含规则名） |
| ET1 | 随机矩阵 ×3 种子：Eth-II/LLC/单 VLAN tag × 随机负载 0–1500B（掺 0x00/0xFF/0x55/0xAA 形态）× 广播/组播/单播 MAC × ifg {0(→2),96,400} × 钟差 ±2% | decode(encode(x))==x：MAC/EtherType/vid/length/payload 逐字段零误差；fcs_ok 且无 errors、无告警事件 |
| ET2 | 边界负载形态：全 0xFF（全同值位）/ 全 0x55（帧内近乎全交替，T2 间隔仅 SFD 一处）/ 1500B 最大帧（1518B 恰不 giant） | 时钟恢复不退化；1518B 恰不 giant；jitter+drift 下零误差 |
| ET3 | 0x8100 单 VLAN tag（TCI→vid 12 位、内层 EtherType 后移） | vlan/vid/ethertype 正确、payload 从 tag 后起 |
| ET4 | padding 语义：LLC 声明 4B（填充剔除 padded）、Eth-II 4B（填充 L2 不可判定、原样携带）、LLC 恰 46B（无填充） | LLC payload==声明且 padded=True；Eth-II payload==46B 含补零且 padded=False |
| ET5 | fcs_error_at 首/中/尾逐帧注入 | fcs 错误字段 + fcs_ok=False，字段照常解出，其余帧零误差不中断 |
| ET6 | runt_at 注入（截断 32B） | runt 错误 + fcs_ok=None（结构不可信），前后帧不受影响 |
| ET7 | extra_bits_at 尾部多 1 位 | alignment 错误、帧字节完整（FCS 仍成立）、解码不中断 |
| ET8 | IFG 扰动 {0→2,1,96,400} × 前导码缺损 {56,16,8,0}（SFD 恒在） | 全部零误差同步恢复；IFG 下限回空闲可分帧 |
| ET9 | 抖动 0.05–0.15 UI × 钟差 {0,±2%,8k,−15k ppm} × 5 组 | 锚定采样逐位重锚吸收，字段零误差 |
| ET10 | 配置错误：speed 非 10m / 通道缺失 / TD+==TD− / 长度域与 payload 不一致 / preamble 非字节对齐 | 构建期 ValueError（fail fast） |
| ET11 | 探头极性对调（TD+/TD− 互换解码） | 位流取反 → SFD/FCS 诚实失配（不误报成功），不崩溃 |
| IP1–IP6 | ipv4 字节层往返：随机矩阵 ×3 种子（地址 0.0.0.0/255.255.255.255 等全交叉 × 协议号 × TTL/DSCP/ECN/ID/DF × options 0–40B × 掺边界字节随机负载 0–1400B）；frag_offset 边界 0/8/65528、分片 MF 如实报告不重组；checksum_error 注入；total_len 三态（padding 剔除/越出实收 truncated/小于头长 length）；version≠4；编码端配置错误 fail fast | decode(encode(x))==x 逐字段零误差零告警；错误即字段解码不断流；to_dict 过 schema |
| TC1–TC5 | tcp 字节层往返：随机矩阵 ×3 种子（端口 0/1/65535 × seq/ack u32 边界 × 8 项标志位集全随机 × window/urgent × options 0–12B × 随机负载）；标志可读串⇄位集互转；checksum_error 与伪头地址错位负样本；<20B/坏 data_offset；tcp.flow 聚合（方向四元组/字节数/SYN→FIN/seq 回退重传=1）且 flows=False 可关 | 同上；伪头校验和恒过；事件全局时间有序 |
| UD1–UD4 | udp 字节层往返：随机矩阵 ×3 种子（边界端口 × 随机负载含空）；checksum_zero=0x0000 未计算不校验；checksum_error 注入；length_delta 双向（声明<实收=填充剔除非错误/声明>实收=length）；<8B truncated；上游缺地址不臆测 | 同上；伪头校验和恒过 |
| X1（链） | 分路语义字节层锚点：非本族 kind/协议号（ICMP=1、UDP→TCP、ARP 帧）静默丢弃不误报；图路径全链（ethernet→ipv4→{tcp,udp} 链式锁定、错误注入、分片、流汇总）见 tests/integration/test_tcpip_chain.py | 丢弃计数可见、逐层事件字段与 payload 无损 |
| SMB1 | 随机矩阵 ×3 种子：全操作词表（Send/Receive Byte、Write/Read Byte、Word、Process Call、Block W/R count 2..32）× pec on/off × 随机 addr/command/data（掺 0x00/0xFF/0x55/0xAA 形态）× freq {50k,100k,400k}；歧义锚点：block_read(count=3) 带 PEC 判别可还原、无 PEC 按固定形状优先（process_call）；auto 探测 pec_ok / 无 PEC 流量零误报 / 翻转报 pec；编码端 fail fast（未知 op、count=1、block 33）；final_nack 透传 | decode(encode_smbus→encode_i2c)==x：op/addr/command/data/pec_ok 逐字段零误差；错误即字段解码不中断；to_dict 过 schema；事件全局时间有序 |
| SMB2 | 错误注入（图路径 lock i2c→lock smbus）：PEC 字节翻转（auto）、write/read 侧 block count=33、波形截断（末笔无 STOP）、读末字节 NACK | `pec`/`block_len`/`truncated`/`nack` 错误字段各就位，缺陷不中断后续事务；字节照实呈现 |
| SMB3 | 分层链编排：上游未锁报错、锁定回执、chained 图形状、upstream_key/指纹/注入映射继承、两层报告并存、档案 save/open 重建链（i2c_source 物化） | 全部按 ADR-027 语义成立；smbus.transaction 逐字段无损 |
| P1 | 三种 mode 语义（first_after 值/窗口闭区间边界、open 半开到下一 from、duration、gap 排序相邻）；unmatched 诚实计数；匹配不消耗（重叠 from 同 to 双命中）；gap n<2 空指标 | tests/unit/test_perf.py：值与 instances 逐字段符合 ADR-028 定义 |
| P2 | p95 nearest-rank 锚点（n=1/2/19/20/21/40/100）；median 偶数取中；单位换算 us/ms/s；9 位有效数字舍入；空输入全 None | tests/unit/test_perf.py |
| P3 | 指标声明校验拒绝项：strict keys、非法 mode/window/unit、from==to、duration/gap 多写 to、族通配、缺 from | tests/unit/test_perf.py + tests/unit/test_config_perf.py |
| P4 | [runs.X.perf] 配置：threshold 无对应 metric / 未知键 / 非正值 / 空 metrics 拒绝；无 perf 节 = None；validate 对 perf 声明期错误退出码 1 | tests/unit/test_config_perf.py |
| P5 | perf-demo 端到端（examples/perf-demo 真跑）：两 run 产出 perf.json/perf.md、slow median≈10µs / fast<1µs、summary perf 摘要键、index 提及 | tests/integration/test_perf_metrics.py |
| P6 | diff --perf：slow→fast Δ=−9.5µs 差异退出码 1 不判 REGRESSION；fast→slow +9.5µs REGRESSION；自身对比退出码 0；无阈值只呈现；坏结构 fail fast | tests/integration/test_perf_metrics.py |
| P7 | 增量指纹：不改 perf 配置旧 perf.json 沿用（mtime 不变、sink 全 skipped）；改指标/阈值全部 sink 重算且 config_sha 随配置变；跳过时 summary perf 摘要取自旧文件 | tests/integration/test_perf_metrics.py |
| P8 | MCP：get_perf_metrics 出现于 stage-3（工具数 6/11/20）、stage-1/2 不出现；duration 指标 md/json 两格式；from==to 声明错误 → isError 配置消息 | tests/mcp/test_progressive_disclosure.py |
| P9 | encode_spi cs_lead_clocks：lead 拉长 CS 激活→首采样沿距离且无边沿解码透明；默认 0 既有波形逐字节不变；负值/非整数 ValueError | tests/integration/test_perf_metrics.py（demo 路径）+ tests/property/test_i2c_spi_roundtrip.py（缺省回归） |

## 真实样本（`tests/data/`，自本机采集目录复制的小文件）

| 文件 | 来源 | 用途 |
|---|---|---|
| `kingst_probe.csv` | kingstvis `data/probe.csv`（62KB, 2 通道） | kingst_csv 适配器 + 通道名（中文）处理 |
| `kingst_probe_all.csv` | `probe_all.csv`（185KB, 16 通道） | 16 通道位域正确性 |
| `kingst_100k.bin` | `probe_100k_all.bin`（200KB） | kingst_bin → DigitalWave |
| `kingst_100k.kvdat` | `probe_100k.kvdat`（25KB） | kvdat 解析 + **与 bin 位流逐位一致**断言 |
| `mho98_ch1_norm.csv` | rigol `data/ch1_norm_*.csv` | mho98_csv 前导解析 |
| `uplink24ms_ch1.npz` / `ch2.npz` | rigol mho98 真实采集 | 上行黄金（0x01）+ 下行静默诚实拒绝 |

（mcu_adc / saleae 等其余样本由各测试以 tmp_path 自造，不入库。）

## 外部可再分发波形

`tests/data/external/` 保存 UART、I2C、SPI、I3C、AVSBus 的真实或来源明确的
回归资产；逐文件来源、许可证、SHA-256、通道/参数和预期语义见
[`test-assets.md`](test-assets.md)。Sigrok `.sr` 覆盖 metadata/probe/rate、
多段 logic 拼接及 UART/I2C/SPI 离线解码；I3C 与 AVSBus 使用确定性的
MIT 生成向量 CSV。

无明确再分发条款的三个社区 KVDAT 不入 Git。将其合法本地副本目录写入
`DECODEHUB_KVDAT_FIXTURES` 后，测试会执行 KingstVIS 3.6.x 解析和保存 SPI
设置端到端断言；缺失时明确跳过相关用例，不伪造测试数据。

## MCP 冒烟断言

1. `initialize` 结果宣告 `tools.listChanged == true`。
2. 初始 `tools/list` 恰好 6 个（DISCOVERY 集）。
3. `lock_source`（对合成 kingst CSV）后：客户端收到 `notifications/tools/list_changed`；重新 list 得 **11** 个（含 add_source / lock_protocol）；返回文本包含解锁工具名。
4. 越权调用 `run_decode`（在 DISCOVERY）→ 错误消息包含 `lock_protocol` 引导。
5. `lock_protocol(uart)` → **18** 工具；`run_decode` → 计数摘要；`render_timing` 返回内容含 `image/png` ImageContent 与表文本。
6. `reset_session` → 回 6 工具 + list_changed。
7. 多源并行（ADR-008 v1.2）：`add_source` ×2 → 各源独立 `lock_protocol`（可不同协议）→ `run_decode()` 一次并行解码全部源（分节摘要）→ `get_events/render_timing/export_events` 按 source 取数（多源缺省得到引导错误）→ `unlock_protocol` 单源不影响他源。

## 多源合并测试（`tests/unit/test_project_multi_source.py` + MCP 多源）

| 用例 | 断言 |
|---|---|
| 单源向后兼容 | 无前缀、零偏移返回原对象 |
| 双源命名空间与时间轴 | 通道 `别名:` 前缀；t_start/t_end = min/max（平移后） |
| 偏移增量与缓存失效 | set_offsets 未提及源保持原值；merged 记忆化 |
| 模拟平移 + 命名 | t0 平移、名字带前缀 |
| >32 数字通道 | 明确报错 |
| 墙钟对齐 | 差值即偏移；缺 t_wall 报错 |
| **CSV 往返回归** | 浮点 ulp 不得拆裂同时翻转（曾致大量伪 START） |
| 前缀角色映射 | `别名:scl` 等前缀名按后缀匹配（库能力 merged 用） |
| 跨设备混合解码 | SCL 源 A + SDA 源 B（偏移对齐）→ I2C 完整解出（**库能力**，工具层不暴露） |

## 覆盖率与门槛

- 回归门槛：`pytest tests/` 全过 + `scripts/stdio_smoke.py` 进程级冒烟；app/mcp_server 以冒烟路径覆盖为主。
- 所有公共 dataclass 字段在文档（40/41）与代码间保持同名——文档漂移作为 review 检查项。
