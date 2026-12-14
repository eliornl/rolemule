"""Shared constants for the RoleMule HTTP client."""

API_V1_PREFIX = "/api/v1"

# Personal access tokens (``rm_pat_...``) never expire via refresh — the
# server mints JWTs only from JWTs, and a PAT 401 means revoked/unknown.
PAT_PREFIX = "rm_pat_"
