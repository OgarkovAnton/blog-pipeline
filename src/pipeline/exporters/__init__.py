"""Export adapters: ``edit_plan`` → target format (spec: shared.md §7).

Exporters are interchangeable: the pipeline picks one by ``export.target`` and
the same plan renders to CapCut draft, FCPXML, EDL or mp4. Importing this
package registers every adapter; heavy optional engines (``pycapcut``) are
imported lazily inside the adapter.
"""

from __future__ import annotations

from pipeline.exporters.base import Exporter, ExportResult, get_exporter, register_exporter
from pipeline.exporters.capcut import CapcutExporter
from pipeline.exporters.edl import EdlExporter
from pipeline.exporters.fcpxml import FcpxmlExporter
from pipeline.exporters.mp4 import Mp4Exporter

__all__ = [
    "CapcutExporter",
    "EdlExporter",
    "ExportResult",
    "Exporter",
    "FcpxmlExporter",
    "Mp4Exporter",
    "get_exporter",
    "register_exporter",
]
