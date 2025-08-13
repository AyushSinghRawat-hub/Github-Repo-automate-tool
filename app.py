import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import requests
import streamlit as st
from dotenv import load_dotenv

# -----------------------------
# App Config
# -----------------------------
st.set_page_config(page_title="GitHub Repo Copier", page_icon="🐙", layout="centered")

# Load environment variables from .env
load_dotenv()

TARGET_GITHUB_USERNAME = os.getenv("TARGET_GITHUB_USERNAME", "")
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "")
GIT_USER_NAME = os.getenv("GIT_USER_NAME", TARGET_GITHUB_USERNAME)
GIT_USER_EMAIL = os.getenv("GIT_USER_EMAIL", "")
DEFAULT_VISIBILITY_PRIVATE = os.getenv("DEFAULT_VISIBILITY_PRIVATE", "true").lower() == "true"
TARGET_ORG = os.getenv("TARGET_ORG", "").strip()  # optional: create repo under org instead of user

# -----------------------------
# Helpers
# -----------------------------
GITHUB_URL_RE = re.compile(r"^https?://github\.com/(?P<owner>[A-Za-z0-9_.-]+)/(?P<repo>[A-Za-z0-9_.-]+)(?:\.git)?(?:/)?$")


def run(cmd, cwd=None):
    """Run a shell command and return (rc, stdout, stderr). Raises on failure."""
    proc = subprocess.run(
        cmd, cwd=cwd, check=False, capture_output=True, text=True
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"Command failed (rc={proc.returncode}): {' '.join(cmd)}\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    return proc.stdout.strip()


def parse_github_url(url: str):
    m = GITHUB_URL_RE.match(url.strip())
    if not m:
        return None, None
    return m.group("owner"), m.group("repo")


def github_api_headers():
    if not GITHUB_TOKEN:
        raise RuntimeError("GITHUB_TOKEN is not set in environment. See .env setup.")
    return {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "repo-copier-streamlit-app",
    }


def create_github_repo(new_repo_name: str, description: str = "", private: bool = True):
    """Create a new repo under the authenticated user or org. Returns HTML URL and clone URL."""
    payload = {
        "name": new_repo_name,
        "description": description,
        "private": private,
        "auto_init": False,
    }

    if TARGET_ORG:
        url = f"https://api.github.com/orgs/{TARGET_ORG}/repos"
    else:
        url = "https://api.github.com/user/repos"

    r = requests.post(url, json=payload, headers=github_api_headers(), timeout=60)
    if r.status_code not in (201,):
        raise RuntimeError(
            f"Failed to create repo '{new_repo_name}'. Status {r.status_code}. Response: {r.text}"
        )
    data = r.json()
    return data.get("html_url"), data.get("clone_url"), data.get("default_branch", "main")


def ensure_git_config(repo_dir: Path):
    # Configure git identity locally for this repo
    if GIT_USER_NAME:
        run(["git", "config", "user.name", GIT_USER_NAME], cwd=repo_dir)
    if GIT_USER_EMAIL:
        run(["git", "config", "user.email", GIT_USER_EMAIL], cwd=repo_dir)


def get_current_branch(repo_dir: Path):
    try:
        branch = run(["git", "symbolic-ref", "--short", "HEAD"], cwd=repo_dir)
        return branch
    except Exception:
        return None


def write_readme_if_provided(repo_dir: Path, readme_text: str):
    if not readme_text:
        return False
    (repo_dir / "README.md").write_text(readme_text, encoding="utf-8")
    return True


# -----------------------------
# UI
# -----------------------------
st.title("🐙 GitHub Repo Copier")
st.caption("Clone any **public** GitHub repo and push it to **your account** in one go.")

with st.expander("🔧 Environment (read-only)"):
    st.write({
        "TARGET_GITHUB_USERNAME": TARGET_GITHUB_USERNAME,
        "TARGET_ORG": TARGET_ORG or "(none)",
        "DEFAULT_VISIBILITY_PRIVATE": DEFAULT_VISIBILITY_PRIVATE,
        "GIT_USER_NAME": GIT_USER_NAME or "(unset)",
        "GIT_USER_EMAIL": GIT_USER_EMAIL or "(unset)",
        "GITHUB_TOKEN": ("*** set ***" if GITHUB_TOKEN else "MISSING"),
    })

st.markdown("---")

with st.form("repo_form"):
    st.subheader("Source (public) repository")
    src_url = st.text_input(
        "Source repo URL",
        placeholder="https://github.com/owner/repo or https://github.com/owner/repo.git",
    )
    parsed_owner, parsed_repo = parse_github_url(src_url) if src_url else (None, None)

    col1, col2 = st.columns(2)
    with col1:
        src_owner = st.text_input("(Optional) Source owner", value=parsed_owner or "")
    with col2:
        src_repo = st.text_input("(Optional) Source repo name", value=parsed_repo or "")

    st.subheader("Target repository (your account or org)")
    target_repo_name = st.text_input(
        "New repo name (under your account/org)", value=(parsed_repo or "")
    )
    target_description = st.text_input("Description", value="Copied via Streamlit Repo Copier")
    private_repo = st.checkbox("Make repository private", value=DEFAULT_VISIBILITY_PRIVATE)

    st.subheader("README (optional)")
    readme_text = st.text_area(
        "If provided, this will overwrite/replace README.md before pushing.", height=180
    )

    st.subheader("Advanced")
    colA, colB = st.columns(2)
    with colA:
        strip_history = st.checkbox("Start fresh (strip commit history)", value=False,
                                    help="If checked, the new repo will not contain the original commit history.")
    with colB:
        push_all_branches = st.checkbox("Push all branches & tags", value=False,
                                        help="If unchecked, only the default branch is pushed.")

    submitted = st.form_submit_button("🚀 Copy to my GitHub", type="primary")

if submitted:
    # Basic validations
    if not src_url:
        st.error("Please provide a source repo URL.")
        st.stop()
    if not target_repo_name:
        st.error("Please provide a target repo name.")
        st.stop()

    # Parse URL if possible
    owner, repo = parse_github_url(src_url)
    if not owner or not repo:
        st.warning("The source URL didn't look like a standard GitHub repo URL. Proceeding anyway…")

    with st.status("Working…", expanded=True) as status:
        try:
            st.write("1/6 Creating target repository on GitHub…")
            html_url, new_clone_url, default_branch = create_github_repo(
                new_repo_name=target_repo_name,
                description=target_description,
                private=private_repo,
            )
            st.write(f"→ Created: {html_url}")

            st.write("2/6 Cloning source repository locally…")
            tmpdir = Path(tempfile.mkdtemp(prefix="repo-copier-"))
            local_src = tmpdir / "src"
            run(["git", "clone", "--no-checkout", src_url, str(local_src)])
            # Now checkout default branch of source to speed up
            try:
                run(["git", "checkout", "-f"], cwd=local_src)
            except Exception:
                pass  # ignore if detached/no default found

            changed = False
            if strip_history:
                st.write("3/6 Stripping commit history (re-initializing repo)…")
                # Move files out, delete .git, re-init
                work_dir = tmpdir / "work"
                work_dir.mkdir(parents=True, exist_ok=True)
                # Checkout all files to working tree
                run(["git", "checkout", "."], cwd=local_src)
                for item in local_src.iterdir():
                    if item.name == ".git":
                        continue
                    dest = work_dir / item.name
                    if item.is_dir():
                        shutil.copytree(item, dest, dirs_exist_ok=True)
                    else:
                        shutil.copy2(item, dest)
                # Re-init repo
                run(["git", "init"], cwd=work_dir)
                ensure_git_config(work_dir)
                run(["git", "add", "."], cwd=work_dir)
                run(["git", "commit", "-m", "Initial commit (copied)"] , cwd=work_dir)
                repo_dir = work_dir
                changed = True
            else:
                st.write("3/6 Keeping original commit history…")
                repo_dir = local_src
                ensure_git_config(repo_dir)

            # Write README if provided
            if readme_text:
                st.write("4/6 Overwriting README.md…")
                (repo_dir / "README.md").write_text(readme_text, encoding="utf-8")
                run(["git", "add", "README.md"], cwd=repo_dir)
                run(["git", "commit", "-m", "Update README via Repo Copier"], cwd=repo_dir)
                changed = True

            st.write("5/6 Setting new remote and pushing…")
            # Replace origin with authenticated URL containing token to allow push
            # Use https URL with token embedded for this one-time push; do not store token beyond this process.
            if GITHUB_TOKEN:
                authed_url = new_clone_url.replace(
                    "https://", f"https://{TARGET_GITHUB_USERNAME}:{GITHUB_TOKEN}@"
                ) if TARGET_GITHUB_USERNAME else new_clone_url.replace(
                    "https://", f"https://{GITHUB_TOKEN}:x-oauth-basic@"
                )
            else:
                raise RuntimeError("GITHUB_TOKEN missing; cannot push.")

            # Set remote
            try:
                run(["git", "remote", "remove", "origin"], cwd=repo_dir)
            except Exception:
                pass
            run(["git", "remote", "add", "origin", authed_url], cwd=repo_dir)

            # Determine which branches to push
            if push_all_branches and not strip_history:
                # Push all refs (branches & tags)
                run(["git", "push", "--mirror", "origin"], cwd=repo_dir)
                pushed_branch = default_branch
            else:
                # Push current branch or create main
                current_branch = get_current_branch(repo_dir)
                if not current_branch:
                    current_branch = "main"
                    run(["git", "checkout", "-b", current_branch], cwd=repo_dir)
                    # Ensure at least one commit exists
                    if not changed:
                        Path(repo_dir / ".gitkeep").write_text("", encoding="utf-8")
                        run(["git", "add", ".gitkeep"], cwd=repo_dir)
                        run(["git", "commit", "-m", "Initial commit"], cwd=repo_dir)
                run(["git", "push", "-u", "origin", current_branch], cwd=repo_dir)
                # Push tags if any
                try:
                    run(["git", "push", "--tags", "origin"], cwd=repo_dir)
                except Exception:
                    pass
                pushed_branch = current_branch

            st.write("6/6 Cleaning up…")
            shutil.rmtree(tmpdir, ignore_errors=True)

            status.update(label="✅ Done!", state="complete")
            st.success(f"Copied to {html_url} (branch: {pushed_branch})")
            st.link_button("Open new repository", html_url)

        except Exception as e:
            status.update(label="❌ Failed", state="error")
            st.error(str(e))
