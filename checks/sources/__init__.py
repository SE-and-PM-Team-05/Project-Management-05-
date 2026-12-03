"""Registry of all source adapters (REQ-MAINT-003): adding a source means adding one line here.

The order of ADAPTERS is the order of the checks in every response.
"""

from .bmf import BmfAdapter
from .firmenbuch import FirmenbuchAdapter
from .gisa import GisaAdapter
from .hfu import HfuAdapter
from .registry import validate
from .vies import ViesAdapter

ADAPTERS = validate(
    [
        ViesAdapter(),
        BmfAdapter(),
        HfuAdapter(),
        FirmenbuchAdapter(),
        GisaAdapter(),
    ]
)
