# =============================================================================
# CONSTANTS AND CONFIGURATION
# =============================================================================

from __future__ import annotations

import getpass
import sys
from typing import Optional

import typer

from rolemule_client.constants import PAT_PREFIX
from rolemule_client.errors import ApiClientError, ExitCode
from cli.config import Credentials, clear_credentials, load_credentials, mask_token, save_credentials
from cli.context import CliContext
from cli.output import _now_iso, emit, emit_error, make_client, persist_auth_response

auth_app = typer.Typer(help="Login, logout, and token management.")
token_app = typer.Typer(help="Manage locally stored JWT and server-side personal access tokens.")
auth_app.add_typer(token_app, name="token")


# =============================================================================
# CLASSES/FUNCTIONS
# =============================================================================


def _require_tty_for_secret(cli_ctx: CliContext, action: str) -> None:
    if not sys.stdin.isatty():
        emit_error(
            cli_ctx,
            ApiClientError(
                f"{action} requires an interactive terminal (use a TTY).",
                status_code=400,
                exit_code=ExitCode.ERROR,
            ),
        )


@auth_app.command("login")
def login(
    ctx: typer.Context,
    email: Optional[str] = typer.Option(None, "--email", "-e", help="Account email (prompted if omitted)"),
    remember_me: bool = typer.Option(False, "--remember-me", help="Extended session duration"),
) -> None:
    """Log in with email and password."""
    cli_ctx: CliContext = ctx.obj
    _require_tty_for_secret(cli_ctx, "login")
    if not email:
        email = typer.prompt("Email")
    password = getpass.getpass("Password: ")
    client = make_client(cli_ctx)
    try:
        data = client.auth.login(email, password, remember_me=remember_me)
    except ApiClientError as exc:
        emit_error(cli_ctx, exc)

    persist_auth_response(data, email_hint=email)
    # Never echo the access token to stdout — it is already persisted to
    # the 0600 credentials file (refresh strips it the same way).
    emit(
        cli_ctx,
        {k: v for k, v in data.items() if k != "access_token"},
        human=f"Logged in as {data.get('user', {}).get('email', email)}",
    )


@auth_app.command("logout")
def logout(ctx: typer.Context) -> None:
    """Log out and clear local credentials."""
    cli_ctx: CliContext = ctx.obj
    if cli_ctx.access_token:
        client = make_client(cli_ctx)
        try:
            client.auth.logout()
        except ApiClientError:
            # Best-effort remote logout; always clear local credentials below.
            pass
    was_logged_in = bool(cli_ctx.access_token)
    clear_credentials()
    emit(
        cli_ctx,
        {"logged_out": True, "was_logged_in": was_logged_in},
        human="Logged out." if was_logged_in else "Not logged in (nothing to clear).",
    )


@auth_app.command("whoami")
def whoami(ctx: typer.Context) -> None:
    """Show current authenticated user."""
    cli_ctx: CliContext = ctx.obj
    if not cli_ctx.access_token:
        emit(cli_ctx, {"authenticated": False}, human="Not logged in. Run: rolemule auth login")
        raise typer.Exit(code=int(ExitCode.AUTH_OR_PROFILE))

    client = make_client(cli_ctx)
    try:
        data = client.auth.verify()
    except ApiClientError as exc:
        emit_error(cli_ctx, exc)

    emit(
        cli_ctx,
        data,
        human=(
            f"email={data.get('email')} "
            f"profile_completed={data.get('profile_completed')}"
        ),
    )


@auth_app.command("refresh")
def refresh(ctx: typer.Context) -> None:
    """Refresh the JWT access token."""
    cli_ctx: CliContext = ctx.obj
    if not cli_ctx.access_token:
        typer.secho("Not logged in.", fg="red", err=True)
        raise typer.Exit(code=int(ExitCode.AUTH_OR_PROFILE))
    if cli_ctx.access_token.startswith(PAT_PREFIX):
        typer.secho(
            "Personal access tokens do not refresh — create a new one: rolemule auth token create --save --name <label>",
            fg="red",
            err=True,
        )
        raise typer.Exit(code=int(ExitCode.AUTH_OR_PROFILE))

    client = make_client(cli_ctx)
    try:
        data = client.auth.refresh()
    except ApiClientError as exc:
        emit_error(cli_ctx, exc)

    persist_auth_response(data)
    emit(cli_ctx, {"refreshed": True, "expires_in": data.get("expires_in")}, human="Token refreshed.")


@auth_app.command("register")
def register(
    ctx: typer.Context,
    full_name: Optional[str] = typer.Option(None, "--name", help="Full name (prompted if omitted)"),
    email: Optional[str] = typer.Option(None, "--email", "-e", help="Account email (prompted if omitted)"),
) -> None:
    """Register a new account (local accounts are login-ready immediately)."""
    cli_ctx: CliContext = ctx.obj
    _require_tty_for_secret(cli_ctx, "register")
    if not full_name:
        full_name = typer.prompt("Full name")
    if not email:
        email = typer.prompt("Email")
    password = getpass.getpass("Password: ")
    confirm = getpass.getpass("Confirm password: ")
    client = make_client(cli_ctx)
    try:
        data = client.auth.register(full_name, email, password, confirm)
    except ApiClientError as exc:
        emit_error(cli_ctx, exc)

    # Do not persist the register token (docs/cli-reference.md canonical:
    # run `auth login` afterwards). The returned token is login-ready
    # immediately — there is no email-verification step in local auth.
    emit(
        cli_ctx,
        {
            "registered": True,
            "email": email,
            "message": data.get("message"),
            "next_step": "rolemule auth login",
        },
        human=(
            f"Account created for {email}. "
            "Log in to save your session: rolemule auth login"
        ),
    )


@auth_app.command("extension-status")
def extension_status(ctx: typer.Context) -> None:
    """Show auth status (extension-compatible payload)."""
    cli_ctx: CliContext = ctx.obj
    if not cli_ctx.access_token:
        emit_error(
            cli_ctx,
            ApiClientError(
                "Not logged in. Run `rolemule auth login` first.",
                status_code=401,
                error_code="AUTH_1005",
                exit_code=ExitCode.AUTH_OR_PROFILE,
            ),
        )
    client = make_client(cli_ctx)
    try:
        data = client.auth.extension_status()
    except ApiClientError as exc:
        emit_error(cli_ctx, exc)
    emit(cli_ctx, data)


@auth_app.command("change-password")
def change_password(ctx: typer.Context) -> None:
    """Change password for the logged-in account."""
    cli_ctx: CliContext = ctx.obj
    if not cli_ctx.access_token:
        emit_error(
            cli_ctx,
            ApiClientError(
                "Not logged in. Run `rolemule auth login` first.",
                status_code=401,
                error_code="AUTH_1005",
                exit_code=ExitCode.AUTH_OR_PROFILE,
            ),
        )
    _require_tty_for_secret(cli_ctx, "change-password")
    current = getpass.getpass("Current password: ")
    new_pw = getpass.getpass("New password: ")
    confirm = getpass.getpass("Confirm new password: ")
    client = make_client(cli_ctx)
    try:
        data = client.auth.change_password(current, new_pw, confirm)
    except ApiClientError as exc:
        emit_error(cli_ctx, exc)
    # The server invalidates all existing tokens and returns a fresh
    # access_token — persist it, or the stored (now-revoked) credential
    # 401s every later command with no explanation. Never echo it either.
    persist_auth_response(data)
    emit(
        cli_ctx,
        {k: v for k, v in data.items() if k != "access_token"},
        human=data.get("message", "Password changed."),
    )


@token_app.command("set")
def token_set(
    ctx: typer.Context,
    from_stdin: bool = typer.Option(False, "--from-stdin", help="Read JWT from stdin"),
    token: Optional[str] = typer.Option(None, "--token", help="JWT string (avoid in shell history)"),
) -> None:
    """Store a JWT locally (for Google OAuth users)."""
    cli_ctx: CliContext = ctx.obj
    if token and from_stdin:
        emit_error(
            cli_ctx,
            ApiClientError(
                "Provide only one of --token or --from-stdin.",
                status_code=400,
                exit_code=ExitCode.ERROR,
            ),
        )
    raw = token
    if from_stdin:
        raw = sys.stdin.read().strip()
    elif raw is None:
        _require_tty_for_secret(cli_ctx, "token set")
        raw = getpass.getpass("Paste access token: ").strip()

    if not raw:
        typer.secho("No token provided.", fg="red", err=True)
        raise typer.Exit(code=int(ExitCode.ERROR))

    try:
        save_credentials(
            Credentials(
                access_token=raw,
                saved_at=_now_iso(),
            )
        )
    except RuntimeError as exc:
        typer.secho(f"Could not save token: {exc}", fg="red", err=True)
        raise typer.Exit(code=int(ExitCode.CONFIG)) from exc
    emit(cli_ctx, {"saved": True}, human="Token saved.")


@token_app.command("show")
def token_show(ctx: typer.Context) -> None:
    """Show masked locally stored token."""
    cli_ctx: CliContext = ctx.obj
    creds = load_credentials()
    if not creds:
        emit(cli_ctx, {"present": False}, human="No token stored.")
        raise typer.Exit(code=int(ExitCode.AUTH_OR_PROFILE))

    emit(
        cli_ctx,
        {"present": True, "email": creds.email, "token": mask_token(creds.access_token)},
        human=f"email={creds.email or 'unknown'} token={mask_token(creds.access_token)}",
    )


@token_app.command("create")
def pat_create(
    ctx: typer.Context,
    name: str = typer.Option(..., "--name", "-n", help="Label for this token"),
    expires_days: int = typer.Option(90, "--expires-days", min=1, max=365, help="Days until expiry"),
    save: bool = typer.Option(False, "--save", help="Store PAT in ~/.rolemule/credentials.json"),
) -> None:
    """Create a server-side personal access token (shown once)."""
    cli_ctx: CliContext = ctx.obj
    if not cli_ctx.access_token:
        emit_error(
            cli_ctx,
            ApiClientError(
                "Not logged in. Run `rolemule auth login` first.",
                status_code=401,
                error_code="AUTH_1005",
                exit_code=ExitCode.AUTH_OR_PROFILE,
            ),
        )
    client = make_client(cli_ctx)
    try:
        data = client.auth.create_pat(name, expires_days=expires_days)
    except ApiClientError as exc:
        emit_error(cli_ctx, exc)

    if save:
        token = data.get("token")
        if token:
            existing = load_credentials()
            email = (existing.email if existing else None) or (
                cli_ctx.credentials.email if cli_ctx.credentials else None
            )
            try:
                save_credentials(
                    Credentials(
                        access_token=str(token),
                        email=str(email) if email else None,
                        saved_at=_now_iso(),
                    )
                )
            except RuntimeError as exc:
                typer.secho(
                    f"Token created but could not be saved locally: {exc} "
                    "Copy the token above to keep it.",
                    fg="red",
                    err=True,
                )
            else:
                data = {**data, "saved": True}

    if cli_ctx.output_format == "json":
        emit(cli_ctx, data)
    else:
        lines = [
            f"Token created: {data.get('name')} (prefix {data.get('token_prefix')})",
            f"Save this token now — it will not be shown again:\n{data.get('token')}",
        ]
        if save:
            lines.append("Saved to ~/.rolemule/credentials.json")
        emit(cli_ctx, data, human="\n".join(lines))


@token_app.command("list")
def pat_list(ctx: typer.Context) -> None:
    """List personal access tokens (metadata only)."""
    cli_ctx: CliContext = ctx.obj
    if not cli_ctx.access_token:
        emit_error(
            cli_ctx,
            ApiClientError(
                "Not logged in. Run `rolemule auth login` first.",
                status_code=401,
                error_code="AUTH_1005",
                exit_code=ExitCode.AUTH_OR_PROFILE,
            ),
        )
    client = make_client(cli_ctx)
    try:
        data = client.auth.list_pats()
    except ApiClientError as exc:
        emit_error(cli_ctx, exc)

    tokens = data.get("tokens") or []
    if cli_ctx.output_format == "json":
        emit(cli_ctx, data)
    else:
        if not tokens:
            emit(cli_ctx, data, human="No personal access tokens.")
        else:
            lines = []
            for row in tokens:
                status = "active" if row.get("active") else "revoked"
                lines.append(
                    f"{row.get('id')}  {row.get('name')}  {row.get('token_prefix')}…  {status}"
                )
            emit(cli_ctx, data, human="\n".join(lines))


@token_app.command("revoke")
def pat_revoke(
    ctx: typer.Context,
    token_id: str = typer.Argument(..., help="Personal access token UUID"),
) -> None:
    """Revoke a personal access token by ID."""
    cli_ctx: CliContext = ctx.obj
    if not cli_ctx.access_token:
        emit_error(
            cli_ctx,
            ApiClientError(
                "Not logged in. Run `rolemule auth login` first.",
                status_code=401,
                error_code="AUTH_1005",
                exit_code=ExitCode.AUTH_OR_PROFILE,
            ),
        )
    client = make_client(cli_ctx)
    try:
        data = client.auth.revoke_pat(token_id)
    except ApiClientError as exc:
        emit_error(cli_ctx, exc)
    emit(cli_ctx, data, human=data.get("message", "Token revoked."))
