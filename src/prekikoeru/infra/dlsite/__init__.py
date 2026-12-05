"""DLsite 元数据、缓存、限速与封面图标。"""

from prekikoeru.infra.dlsite.cache import MetadataCache
from prekikoeru.infra.dlsite.client import (
    DlsiteClient,
    HttpStatusError,
    HttpxTransport,
    HttpTransport,
    TransportError,
)
from prekikoeru.infra.dlsite.errors import (
    MetadataError,
    MetadataNotFound,
    RenameError,
)
from prekikoeru.infra.dlsite.icon import IconError, IconResult, write_folder_icon
from prekikoeru.infra.dlsite.models import (
    WorkMetadata,
    normalize_workno,
    parse_language_editions,
    parse_product,
)
from prekikoeru.infra.dlsite.service import MetadataService

__all__ = [
    "DlsiteClient",
    "HttpStatusError",
    "HttpTransport",
    "HttpxTransport",
    "IconError",
    "IconResult",
    "MetadataCache",
    "MetadataError",
    "MetadataNotFound",
    "MetadataService",
    "RenameError",
    "TransportError",
    "WorkMetadata",
    "normalize_workno",
    "parse_language_editions",
    "parse_product",
    "write_folder_icon",
]
