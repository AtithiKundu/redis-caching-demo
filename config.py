"""Settings for the project. Change values here, not inside the other files."""
import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

DATABASE_PATH = os.path.join(BASE_DIR, "products.db")
REDIS_URL = os.environ.get("REDIS_URL", "redis://localhost:6379/0")

# "auto"       = use real Redis if it answers, otherwise simulate it
# "simulation" = always simulate Redis inside Python
CACHE_MODE = os.environ.get("CACHE_MODE", "auto")

KEY_PREFIX = "rcd:"          # all our Redis keys start with this

DEFAULT_TTL = 60             # seconds a cached product lives
MIN_TTL, MAX_TTL = 5, 300

DEFAULT_DB_DELAY_MS = 100    # artificial delay that imitates a slow, remote database
MAX_DB_DELAY_MS = 1000

FLUSH_INTERVAL = 10          # Write-Behind: save waiting changes every N seconds

HOST = "127.0.0.1"           # only your own computer can open the dashboard
PORT = int(os.environ.get("PORT", "5000"))
