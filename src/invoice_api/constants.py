# Max value of a PostgreSQL INTEGER (2^31 - 1). Larger ids would cause
# "integer out of range" (500), so they are rejected at the edge (422).
POSTGRES_INT_MAX = 2_147_483_647

DEFAULT_PAGE_SIZE = 20
# Lists that are not paged (trash, tags) stop here, whatever the user has accumulated.
LIST_MAX_ROWS = 500

# Response header with the `after` value of the next page of a list.
NEXT_CURSOR_HEADER = "X-Next-Cursor"

# Value of the WWW-Authenticate header on 401 responses.
BEARER_SCHEME = "Bearer"
# What a personal API key starts with, so it is told apart from a session token.
API_KEY_PREFIX = "inv_"

# One message for the 409 whether the duplicate is found by the invoice
# endpoints or by the extraction.
INVOICE_DUPLICATE_DETAIL = "An invoice with this number already exists for this supplier"

# The rate limiter keeps its events for this long, so no window may be longer.
RATE_LIMIT_MAX_WINDOW_MINUTES = 24 * 60

# Claims every access token carries and that decoding insists on, so a token minted by
# something else that shares the key (another service, a test) is not accepted here.
TOKEN_ISSUER = "invoice-api"
TOKEN_AUDIENCE = "invoice-api-users"
