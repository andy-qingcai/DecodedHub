"""I3C protocol module — self-describing plugin (ADR-026: the folder is the
whole unit; adding a protocol touches nothing outside it).

decode.py SDR decoder node / encode.py synthesizing encoder /
binding.py protocol binding (ADR-014) / present.py presentation (ADR-013) /
events.py event types / README.md rationale. Importing this package performs
all registrations; the PLUGIN descriptor feeds directory discovery in plugins.
"""

from ...plugins import PluginDescriptor

from .decode import I3cDecodeNode   # noqa: F401  @register decoder node (before binding)
from . import binding as _binding   # noqa: F401  ProtocolBinding registration (ADR-014)
from . import present as _present   # noqa: F401  Presentation registration (ADR-013)
from . import encode as _encode     # noqa: F401  synthesizing encoder (tests/samples)
from .events import I3cEvent        # noqa: F401  protocol event (reached via __getattr__)

PLUGIN = PluginDescriptor(protocol="i3c", module=__name__, node_type="i3c_decode")
