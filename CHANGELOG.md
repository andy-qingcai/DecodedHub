# Changelog

## Unreleased

- Behavior change (engine hardening): chained protocol locks and
  `protocol_catalog()` no longer expose/route slicer parameters
  (`threshold`/`hysteresis`/`names`) — chained bindings (ADR-027) never build
  a slicer node, so the catalog no longer promises parameters that lock
  rejects, and analog-source chain locks no longer silently persist unroutable
  ones.
- Behavior change (engine hardening): `register_presentation` now rejects
  cross-family CSV column-name collisions at registration time with a
  `ValueError`, replacing the previous first-registrant-wins silent yield that
  surfaced only as mixed-data columns in exports. Same-semantics shared
  columns (the 7 pre-existing pairs, e.g. `read` for i2c/i3c and `word_bits`
  for i2s/spi) are now declared explicitly via the new
  `Presentation.shared_csv_columns` field; exported CSV headers are unchanged.
- Add layered TCP/IP decode chain over the ADR-027 upstream mechanism
  (`protocols/ipv4` + `protocols/tcp` + `protocols/udp`, chaining
  `ethernet -> ipv4 -> {tcp, udp}`): pure event-consumer nodes parse IPv4
  headers (checksum, fragmentation flags reported without reassembly, options
  length), TCP segments with pseudo-header checksum and directional flow
  summary events (per 4-tuple byte/segment counts, seq-fallback retransmit
  detection), and UDP datagrams (zero checksum = unverified), with byte-level
  synthesis encoders (`encode_ipv4/encode_tcp/encode_udp`) exposing checksum/
  length/fragment fault injection, a full graph-path chain integration test,
  and byte-layer roundtrip property matrices.
- Add SMBus 2.0 decoding as a layered chain over I2C (`protocols/smbus`,
  ADR-027, second real upstream consumer after ipv4←ethernet): the pure
  event consumer `smbus_decode` classifies `i2c.transfer` summaries into
  Send/Receive Byte, Write/Read Byte, Word (low byte first), Process Call
  and Block Write/Read (N≤32) transactions, validates PEC (CRC-8 poly 0x07,
  `pec` auto/on/off, with PEC coverage doubling as a shape discriminator for
  ambiguous combined transfers), passes nack/truncated through from upstream,
  extracts the `data` payload, and ships a synthesis encoder emitting i2c
  transaction structures for `encode_i2c` round trips.
- Add passive Ethernet 10BASE-T decoding from the TD+/TD- digital differential
  pair: Manchester clock recovery, envelope/SFD framing, EtherType/LLC and
  single VLAN tag parsing, CRC-32 FCS validation with runt/giant/alignment
  error fields, payload extraction hook, and a synthesis encoder with IFG,
  preamble, jitter/drift and FCS/runt/alignment fault injection.
- Add passive ARINC 429 decoding (`protocols/a429`): differential bipolar RZ
  three-state from an a_pos/a_neg digital pair, self-clocking pulse sampling,
  gap-delimited 32-bit words (no sync word), auto 100k/12.5k speed arbitration
  with mixed-speed warning, octal label with MSB-first wire order, odd parity,
  and gap/parity/truncation reported as event error fields.
- Add the decoder authoring guide (docs/44): per-file contracts, copyable
  templates, load-chain semantics, test/registration requirements, and a PR
  checklist for the folder-as-plugin workflow (ADR-026).
- Protocol plugins are now discovered by scanning `decode/protocols/` folders
  for a self-describing `PLUGIN` descriptor: adding a protocol touches only its
  own folder, no central file (ADR-026).
- Per-protocol event types moved to `protocols/<p>/events.py` and payload
  extractors to `protocols/<p>/payload.py`; legacy import paths
  (`decodehub.decode.events.UartEvent`, `decode.synth.encode_uart`, ...) keep
  working via lazy forwarding.
- Event-export CSV/presentation union column order is now sorted by protocol
  name with `fields` always last (previously registration order); consumers
  parsing by column name are unaffected.

## 0.3.0 - 2026-09-05

- Add passive I3C Basic SDR decoding with CCC, DAA, parity/T-bit validation,
  legacy-I2C mode, and explicit ambiguity/HDR diagnostics.
- Add passive AVSBus controller/target decoding with CRC-3 and resynchronization.
- Add native Sigrok `.sr` ingestion and KingstVIS 3.6.x saved SPI settings.
- Add protocol plugin API v1, event/report schema 1.0, registry-derived runtime
  capabilities, and alternative-role channel binding.
- Add provenance-tracked public-domain and generated waveform regressions.
- Add Python 3.11-3.13 CI and portable process-level MCP smoke coverage.
