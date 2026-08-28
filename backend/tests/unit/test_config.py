"""Configuration normalization for managed/serverless providers."""

import re

from app.config import normalize_database_url, settings


def test_neon_database_url_is_normalized_for_asyncpg():
    value = (
        "postgresql://user:secret@example.neon.tech/agrisense"
        "?sslmode=require&channel_binding=require"
    )
    assert normalize_database_url(value) == (
        "postgresql+asyncpg://user:secret@example.neon.tech/agrisense?ssl=require"
    )


def test_docker_asyncpg_database_url_is_unchanged():
    value = "postgresql+asyncpg://argi:secret@db:5432/argi"
    assert normalize_database_url(value) == value


def test_legacy_postgres_scheme_is_supported():
    assert normalize_database_url("postgres://u:p@host/db") == (
        "postgresql+asyncpg://u:p@host/db"
    )


def test_cors_regex_allows_only_agrisense_deployments_in_owner_team():
    pattern = re.compile(settings.CORS_ORIGIN_REGEX)

    assert pattern.fullmatch(
        "https://agrisense-r5dxw2lrp-sefayets-projects.vercel.app"
    )
    assert pattern.fullmatch(
        "https://agrisense-git-main-sefayets-projects.vercel.app"
    )
    assert not pattern.fullmatch(
        "https://unrelated-r5dxw2lrp-sefayets-projects.vercel.app"
    )
    assert not pattern.fullmatch(
        "https://agrisense-r5dxw2lrp-someone-elses-projects.vercel.app"
    )


async def test_cors_preflight_accepts_agrisense_vercel_deployment(client):
    origin = "https://agrisense-r5dxw2lrp-sefayets-projects.vercel.app"
    response = await client.options(
        "/api/auth/register",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        },
    )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == origin
