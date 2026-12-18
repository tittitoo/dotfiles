#!/usr/bin/env -S uv run --quiet --no-upgrade --script
# /// script
# requires-python = "~=3.12"
# dependencies = [
# "click",
# "xlwings",
# "python-decouple",
# "pandas",
# "pypdf",
# "docx2pdf",
# "reportlab",
# "openpyxl",
# "playwright",
# ]
# ///

# For the import, remember to put it in the script above. Script is read during runtime.
# Heavy imports (docx2pdf, xlwings, pypdf, etc.) are lazy-loaded in commands that need them
import logging
import math
import os
import tomllib
import platform
import re
import shutil
import subprocess
import getpass
from datetime import datetime
from pathlib import Path

import click

# Version
# Recommended is to define in __init__.py but I am doing it here.
__version__ = "0.1.0"

# Handle case for different users. Local SharePoint/OneDrive sync folder naming
# varies per machine (different OneDrive client versions/company display names),
# so the root is detected/confirmed once via `bid setup` and cached here rather
# than hardcoded per username.
username = getpass.getuser()

BID_CONFIG_FILE = Path.home() / ".bid" / "root.txt"

# Known folder layouts from before auto-detection existed. Checked as detection
# candidates so already-working machines don't need to re-run `bid setup`.
_LEGACY_ROOT_CANDIDATES = [
    "~/OneDrive - Jason Electronics Pte Ltd/Shared Documents/",
    "~/Jason Electronics Pte Ltd/Bid Proposal - Documents/",
]


def load_configured_root() -> Path | None:
    "Read the root folder persisted by `bid setup`, if any."
    if BID_CONFIG_FILE.exists():
        saved = Path(BID_CONFIG_FILE.read_text().strip()).expanduser()
        if (saved / "@rfqs").is_dir():
            return saved
    return None


def save_configured_root(root: Path) -> None:
    "Persist the confirmed root folder so future runs skip detection."
    BID_CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    BID_CONFIG_FILE.write_text(str(root) + "\n")


def find_legacy_root() -> Path | None:
    "Check known pre-detection folder layouts."
    for candidate in _LEGACY_ROOT_CANDIDATES:
        path = Path(candidate).expanduser()
        if (path / "@rfqs").is_dir():
            return path
    return None


def search_for_root(max_depth: int = 3, max_scanned: int = 2000) -> Path | None:
    """
    Shallow-search likely local sync roots for a folder containing '@rfqs',
    to find where this machine's SharePoint/OneDrive library actually landed.
    """
    skip_names = {
        "Library",
        "Applications",
        "node_modules",
        ".git",
        ".venv",
        "AppData",
    }
    bases = [Path.home()]
    if platform.system() == "Darwin":
        bases.append(Path.home() / "Library" / "CloudStorage")
    elif platform.system() == "Windows":
        for env_var in ("OneDrive", "OneDriveCommercial"):
            value = os.environ.get(env_var)
            if value:
                bases.append(Path(value))

    seen: set[Path] = set()
    scanned = 0
    stack = [(base, 0) for base in bases if base.is_dir()]
    while stack:
        current, depth = stack.pop()
        if current in seen or scanned > max_scanned:
            continue
        seen.add(current)
        scanned += 1
        try:
            if (current / "@rfqs").is_dir():
                return current
            if depth < max_depth:
                for child in current.iterdir():
                    if (
                        child.is_dir()
                        and not child.name.startswith(".")
                        and child.name not in skip_names
                    ):
                        stack.append((child, depth + 1))
        except (PermissionError, OSError):
            continue
    return None


def resolve_bid_root() -> Path | None:
    return load_configured_root() or find_legacy_root() or search_for_root()


BID_ROOT = resolve_bid_root()

if BID_ROOT is not None:
    RFQ = str(BID_ROOT / "@rfqs") + "/"
    HO = str(BID_ROOT / "@handover") + "/"
    CO = str(BID_ROOT / "@costing") + "/"
    DOCS = str(BID_ROOT / "@docs") + "/"
    TOOLS = str(BID_ROOT / "@tools") + "/"
    BID_ALIAS = f"alias bid=\"uv run --quiet '{(BID_ROOT / '@tools' / 'bid.py').resolve()}'\""
else:
    # Left unresolved on purpose (rather than a guessed path) so existence checks
    # fail clearly and point the user at `bid setup` instead of silently
    # operating on the wrong folder.
    RFQ = HO = CO = DOCS = TOOLS = "~/.bid-not-configured/"
    BID_ALIAS = ""


RESTRICTED_FOLDER = [
    "@rfqs",
    "@costing",
    "@handover",
    "@tools",
    "@commercial-review",
    "@projects",
    "Documents",
]

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)


@click.command()
@click.option("-y", "--yes", is_flag=True, help="Answer yes to the current directory")
def word2pdf(yes: bool):
    """
    (Batch) Convert word file to pdf in given directory.
    Require MS Word to be installed as it is doing the conversion.
    """
    import docx2pdf

    directory = Path.cwd()
    if not yes:
        click.confirm(
            f"The command will convert all the word files (only .docx (case sensitive)) in '{directory}'",
            abort=True,
        )
    docx2pdf.convert(directory)


def normalize_job_code(search_term: str) -> str:
    """Normalize job code input.

    If only 3 digits are given, prepend 'J12' to make a full job code.
    E.g., '786' becomes 'J12786'
    """
    search_term = search_term.strip()
    if search_term.isdigit() and len(search_term) == 3:
        return f"J12{search_term}"
    return search_term


def find_project_folder(search_term: str) -> list[tuple[Path, int]]:
    """Search for project folders matching the search term.

    Searches in @rfqs/<year>/ for years from current year down to 2020.
    Returns list of (folder_path, year) tuples for folders starting with search_term.
    """
    search_term = normalize_job_code(search_term)
    rfqs_path = Path(RFQ).expanduser()

    if not rfqs_path.exists():
        return []

    matches = []
    current_year = datetime.now().year

    for year in range(current_year, 2019, -1):  # Down to 2020
        year_path = rfqs_path / str(year)
        if not year_path.exists():
            continue

        for folder in year_path.iterdir():
            if folder.is_dir() and folder.name.upper().startswith(search_term.upper()):
                matches.append((folder, year))

    return matches


def get_next_vo_number(vo_folder: Path) -> int:
    """Get the next available VO number.

    Scans existing NN-VO folders and returns the next available number.
    """
    if not vo_folder.exists():
        return 1

    existing_numbers = []
    for folder in vo_folder.iterdir():
        if folder.is_dir():
            # Match pattern like "01-VO", "02-VO", etc.
            match = re.match(r"^(\d{2})-VO\b", folder.name)
            if match:
                existing_numbers.append(int(match.group(1)))

    if not existing_numbers:
        return 1

    return max(existing_numbers) + 1


def create_vo_structure(vo_path: Path) -> None:
    """Create the VO subfolder structure."""
    iso_date = datetime.now().strftime("%Y-%m-%d")

    folders = [
        vo_path / "00-ITB" / iso_date,
        vo_path / "01-Commercial" / "00-Arc",
        vo_path / "02-Technical" / "00-Arc",
        vo_path / "03-Supplier" / "00-Arc",
        vo_path / "04-Datasheet" / "00-Arc",
        vo_path / "05-PO" / "00-Arc",
    ]

    for folder in folders:
        folder.mkdir(parents=True, exist_ok=True)


def get_handover_candidates(project_path: Path) -> list[tuple[str, Path]]:
    """Get list of handover candidates for a project.

    Returns list of (display_name, source_path) tuples:
    - Main project folder as "00-MAIN"
    - Any NN-VO folders from 07-VO/
    """
    candidates = [("00-MAIN", project_path)]

    vo_parent = project_path / "07-VO"
    if vo_parent.exists():
        vo_folders = sorted(
            [
                f
                for f in vo_parent.iterdir()
                if f.is_dir() and re.match(r"^\d{2}-VO\b", f.name)
            ],
            key=lambda x: x.name,
        )
        for vo_folder in vo_folders:
            candidates.append((vo_folder.name, vo_folder))

    return candidates


def is_folder_not_empty(path: Path) -> bool:
    """Check if folder exists and is not empty."""
    if not path.exists():
        return False
    return any(path.iterdir())


def is_conforming_handover_folder(folder: Path) -> bool:
    """Check if folder was created by bid ho (has expected structure).

    Returns True if folder doesn't exist (new folder will conform) or
    if it has at least 3 of the expected subfolders.
    """
    if not folder.exists():
        return True  # New folder, will conform

    expected = {
        "00-ITB",
        "01-PO",
        "02-Technical",
        "03-Supplier",
        "04-Datasheet",
        "05-Cost",
    }
    existing = {f.name for f in folder.iterdir() if f.is_dir()}

    # Check if it has at least 3 expected folders
    return len(expected & existing) >= 3


def _copy_with_retry(source: Path, dest: Path, max_retries: int = 3) -> None:
    """Copy a file with retry on timeout.

    OneDrive Files On-Demand (cold files) need to be hydrated from SharePoint
    on first access, which can cause TimeoutError on slow or cold connections.
    Retries with exponential backoff to give OneDrive time to connect.
    """
    import time

    for attempt in range(max_retries):
        try:
            shutil.copy2(source, dest)
            return
        except (TimeoutError, OSError) as e:
            if attempt < max_retries - 1:
                wait = 15 * (attempt + 1)
                click.echo(
                    f"  Timeout copying {source.name}, retrying in {wait}s "
                    f"(attempt {attempt + 2}/{max_retries})..."
                )
                time.sleep(wait)
            else:
                raise


def sync_folder(source: Path, dest: Path) -> bool:
    """One-way mirror sync from source to dest.

    Returns True if sync was performed, False if source was empty/missing.
    Mirrors source to dest: adds new files, updates changed files, deletes
    files in dest that don't exist in source. Empty folders are skipped.
    """
    if not is_folder_not_empty(source):
        return False

    dest.mkdir(parents=True, exist_ok=True)

    # Get only files (not directories) - empty folders like 00-Arc are skipped
    source_files = {p.relative_to(source) for p in source.rglob("*") if p.is_file()}
    dest_files = {p.relative_to(dest) for p in dest.rglob("*") if p.is_file()}

    # Delete files in dest that don't exist in source (purge)
    for rel_path in dest_files - source_files:
        dest_path = dest / rel_path
        if dest_path.exists():
            dest_path.unlink()

    # Clean up empty directories in dest
    for dir_path in sorted(dest.rglob("*"), reverse=True):
        if dir_path.is_dir() and not any(dir_path.iterdir()):
            dir_path.rmdir()

    # Copy/update files from source to dest
    for rel_path in source_files:
        source_path = source / rel_path
        dest_path = dest / rel_path

        # Copy if dest doesn't exist or source is newer
        if (
            not dest_path.exists()
            or source_path.stat().st_mtime > dest_path.stat().st_mtime
        ):
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            _copy_with_retry(source_path, dest_path)

    return True


def perform_handover_sync(source_root: Path, dest_root: Path) -> None:
    """Perform the handover sync operations.

    Args:
        source_root: Source folder (project root or VO folder)
        dest_root: Destination folder in @handover
    """
    dest_root.mkdir(parents=True, exist_ok=True)

    # Define sync mappings: (source_name, dest_name)
    # PO folder differs: a full-structure project (main project, or a VO folder
    # that was set up with the full structure) has 06-PO; a lightweight VO
    # folder (as created by `bid vo`, with no 05-Drawing) has 05-PO instead.
    # Detect from what's actually on disk rather than trusting the VO/main
    # distinction, since some VO folders are set up with the full structure.
    po_source = "06-PO" if (source_root / "06-PO").exists() else "05-PO"

    sync_mappings = [
        ("00-ITB", "00-ITB"),
        (po_source, "01-PO"),
        ("02-Technical", "02-Technical"),
        ("03-Supplier", "03-Supplier"),
        ("04-Datasheet", "04-Datasheet"),
        ("05-Drawing", "06-Drawing"),
    ]

    for source_name, dest_name in sync_mappings:
        source_path = source_root / source_name
        dest_path = dest_root / dest_name

        if sync_folder(source_path, dest_path):
            click.echo(f"  Synced: {source_name} -> {dest_name}")
        else:
            click.echo(f"  Skipped: {source_name} (empty or missing)")

    # Always create 05-Cost folder
    cost_folder = dest_root / "05-Cost"
    cost_folder.mkdir(parents=True, exist_ok=True)
    click.echo("  Created: 05-Cost")


def open_with_default_app(file_path: Path):
    "Open file_path with default application"
    if platform.system() == "Windows":
        try:
            subprocess.run(["explorer", file_path.expanduser().resolve()])
        except Exception as _:
            click.echo("Not yet implemented.")
    elif platform.system() == "Darwin":
        click.launch("file://" + str(file_path.expanduser().resolve()))
    else:
        click.echo("Not implemented for this platform")


def remove_folder(folder_path):
    if os.path.exists(folder_path):
        try:
            shutil.rmtree(folder_path)
            click.echo(f"Deleted: {folder_path}")
            return True
        except OSError as e:
            click.echo(f"Error deleting folder: {e}")
            return False
    else:
        click.echo(f"Folder {folder_path} does not exist.")


def require_rename(file_name: str, flag: bool = False) -> tuple[str, bool]:
    """
    Check if file meets required naming specs
    If not, suggest renaming and the name

    Specs:
    Strip file name of white space at the end
    Put file extension in lowercase
    `word-` to `word -`
    One or more '-' to single '-'
    One or more '_' to single '_'
    One or more ` . ` to single ` `
    ` _word` to ` word`
    One or more `#`, `_` followed by space to single space
    Delete `[` or `]`
    Remove RE, SV, FW, FWD, EXTERNAL, URGENT, 回复 at the start of email, case insensitive
    No double 'space' or more

    """

    file, extension = os.path.splitext(file_name)
    new_file_name = file.strip() + extension.lower()

    new_file_name = re.sub(r"(\b\w+\b)-\s", r"\1 - ", new_file_name)
    # new_file_name = re.sub(r"-{1,}", " ", new_file_name)
    new_file_name = re.sub(r"-{2,}", "-", new_file_name)
    new_file_name = re.sub(r"_{2,}", "_", new_file_name)
    new_file_name = re.sub(r" \.+ ", " ", new_file_name)
    new_file_name = re.sub(r" _(\w+)", r" \1", new_file_name)
    new_file_name = re.sub(r"(#+|_+\s{1,})", r" ", new_file_name)
    new_file_name = re.sub(r"(\[+)", "", new_file_name)
    new_file_name = re.sub(r"(\]+)", "", new_file_name)
    new_file_name = re.sub(r"^(RE(_+|\s{1,}))", "", new_file_name, flags=re.IGNORECASE)
    new_file_name = re.sub(r"^(SV(_+|\s{1,}))", "", new_file_name, flags=re.IGNORECASE)
    new_file_name = re.sub(r"^(AW(_+|\s{1,}))", "", new_file_name, flags=re.IGNORECASE)
    new_file_name = re.sub(r"^(FW(_+|\s{1,}))", "", new_file_name, flags=re.IGNORECASE)
    new_file_name = re.sub(r"^(FWD(_+|\s{1,}))", "", new_file_name, flags=re.IGNORECASE)
    new_file_name = re.sub(
        r"^(回复(_+|\s{1,}))", "", new_file_name, flags=re.IGNORECASE
    )
    new_file_name = re.sub(
        r"^(URGENT(_+|\s{1,}))", "", new_file_name, flags=re.IGNORECASE
    )
    new_file_name = re.sub(
        r"^(EXTERNAL(_+|\s{1,}))", "", new_file_name, flags=re.IGNORECASE
    )
    new_file_name = re.sub(
        r"^(EXTERNALRE(_+|\s{1,}))", "", new_file_name, flags=re.IGNORECASE
    )
    new_file_name = re.sub(r"^(FWD(_+|\s{1,}))", "", new_file_name, flags=re.IGNORECASE)
    new_file_name = re.sub(r"^(FW(_+|\s{1,}))", "", new_file_name, flags=re.IGNORECASE)
    new_file_name = re.sub(r"^(SV(_+|\s{1,}))", "", new_file_name, flags=re.IGNORECASE)
    new_file_name = re.sub(r"^(RE(_+|\s{1,}))", "", new_file_name, flags=re.IGNORECASE)
    # new_file_name = re.sub(
    #     r"(-+|\s{1,})", " ", new_file_name, flags=re.IGNORECASE
    # )  # remove hyphen
    new_file_name = re.sub(r"\s{2,}", " ", new_file_name)
    if new_file_name != file_name:
        flag = True
        return (new_file_name, flag)
    return (file_name, flag)


def rename_file(old_file_name: Path, new_file_name: Path) -> bool:
    "Rename old_file_name to new_file_name"
    try:
        if os.path.exists(new_file_name):
            # Handle case where file with same extension but different case exists
            if new_file_name.suffix != old_file_name.suffix:
                os.rename(old_file_name, new_file_name)
                return True
            # Othereise skip
            click.echo(f"File with the same name as '{new_file_name}' already exists.")
            return False
        os.rename(old_file_name, new_file_name)
        return True
    except OSError as e:
        click.echo(f"Error renaming file: '{old_file_name}' caused by {e}")
        return False


# Create project folder structure
@click.command()
@click.argument("folder_name", default="")
def init(folder_name: str) -> None:
    """
    Create folder structure for project in @rfqs.
    Search for the latest year, create one if it does not exists.
    Then create the required folder structure in it.
    """
    from util import excelx

    # Handle case where @rfqs does not exists
    if not Path(RFQ).expanduser().exists():
        click.echo("The folder @rfqs does not exist. Check if you have access.")
        return

    if folder_name == "":
        folder_name = click.prompt("Please enter folder name to create")
    # Normalize dashes: convert en-dash (–) and em-dash (—) to hyphen-minus (-)
    folder_name = folder_name.replace("–", "-").replace("—", "-")
    current_year = datetime.now().year
    path = Path(RFQ).expanduser()
    folders = []
    for item in path.iterdir():
        if item.is_dir():
            folders.append(item.name)
    if str(current_year) in folders:
        new_path = path / Path(str(current_year))
    else:
        new_path = path / Path(str(current_year))
        new_path.mkdir(exist_ok=True)
    # Create subdirectories if the folder_name not exists
    new_path = new_path / folder_name
    if new_path.exists():
        click.echo("The folder already exists.")
        # Create new commercial Proposal
        if click.confirm(
            "Do you want to create a new Commercial Proposal?", default=True
        ):
            version = click.prompt(
                "Version No, default:", default="B0", show_default=True
            )
            version = str(version).upper()
            template_folder = (
                Path(RFQ).expanduser().parent.absolute().resolve() / "@tools/resources"
            )
            template = "Template.xlsx"
            commercial_folder = new_path / "01-Commercial"
            commercial_file = folder_name + " " + str(version) + ".xlsx"
            jobcode = folder_name.split()[0]
            excelx.create_excel_from_template(
                template_folder,
                template,
                commercial_folder,
                commercial_file,
                jobcode,
                version,
            )
        if click.confirm("Do you want to open the project folder?", abort=True):
            open_with_default_app(new_path)
            return
    else:
        if click.confirm(
            f"'{new_path}' will be created. Continue?", default=True, abort=True
        ):
            new_path.mkdir()
            iso_date = datetime.now().strftime("%Y-%m-%d")
            itb_specs = new_path / "00-ITB" / iso_date
            itb_specs.mkdir(parents=True, exist_ok=True)
            commercial = new_path / "01-Commercial/00-Arc"
            commercial.mkdir(parents=True, exist_ok=True)
            technical = new_path / "02-Technical/00-Arc"
            technical.mkdir(parents=True, exist_ok=True)
            supplier = new_path / "03-Supplier/00-Arc"
            supplier.mkdir(parents=True, exist_ok=True)
            datasheet = new_path / "04-Datasheet/00-Arc"
            datasheet.mkdir(parents=True, exist_ok=True)
            drawing = new_path / "05-Drawing/00-Arc"
            drawing.mkdir(parents=True, exist_ok=True)
            po = new_path / "06-PO/00-Arc"
            po.mkdir(parents=True, exist_ok=True)
            vo = new_path / "07-VO"
            vo.mkdir(parents=True, exist_ok=True)
            toolkit = new_path / "08-Toolkit"
            toolkit.mkdir(parents=True, exist_ok=True)
            click.echo(f"Created fodler {new_path}")
            # Create new commercial Proposal
            if click.confirm(
                "Do you want to create a new Commercial Proposal?", default=True
            ):
                version = click.prompt(
                    "Version No, default:", default="B0", show_default=True
                )
                version = str(version).upper()
                template_folder = (
                    Path(RFQ).expanduser().parent.absolute().resolve()
                    / "@tools/resources"
                )
                template = "Template.xlsx"
                commercial_folder = new_path / "01-Commercial"
                commercial_file = folder_name + " " + str(version) + ".xlsx"
                jobcode = folder_name.split()[0]
                excelx.create_excel_from_template(
                    template_folder,
                    template,
                    commercial_folder,
                    commercial_file,
                    jobcode,
                    version,
                )
            # Ask for the folder to be opened
            if click.confirm(
                "Do you want to open the project folder?",
                abort=True,
            ):
                open_with_default_app(new_path)
        else:
            click.echo("Folder creation aborted.")


@click.command()
@click.argument("folder_name", default="")
@click.option("-d", "--dry-run", is_flag=True, help="Dry run mode")
@click.option("-y", "--yes", is_flag=True, help="Answer yes to the current directory")
@click.option(
    "-r",
    "--remove-git",
    is_flag=True,
    help="Delete .git folder and .gitignore if exists",
)
def clean(folder_name: str, dry_run: bool, remove_git: bool, yes: bool) -> None:
    """
    Clean file names in folder. Default search path is @rfqs.
    If folder is given, clean the folder.
    If not, search the folder in @rfqs and clean.
    """
    if folder_name == "":
        if yes:
            folder_name = Path.cwd().name
        else:
            folder_name = click.prompt(
                (
                    "Please enter folder name to clean. "
                    "Default search path is in @rfqs. \n"
                    "Press `Enter` to choose current folder:"
                ),
                default=Path.cwd().name,
                type=str,
            )
    if (
        folder_name in RESTRICTED_FOLDER
        or folder_name.isdigit()  # Main folder in @rfqs
        or folder_name == Path.home().name
    ):
        click.echo(
            f"You are not allowed to clean '{folder_name}' directly. "
            "Please choose a subfolder."
        )
        return
    if folder_name == Path.cwd().name:
        clean_folder(Path.cwd(), dry_run=dry_run, yes=yes)
    else:
        clean_rfqs(folder_name, remove_git=remove_git, dry_run=dry_run)


def clean_folder(start_path, dry_run=False, yes=False):
    "Clean folder"
    rename_list = []
    for root, _, files in os.walk(start_path):
        for file in files:
            check = require_rename((file))
            if check[1]:
                rename_list.append((root, file, check[0]))
    if not dry_run:
        if not rename_list:
            click.echo("No file required to be renamed. Folder clean 😎")
            return
        click.echo("Here is the list of files to rename.")
        for item in rename_list:
            click.echo(f"{item[1]} -> {item[2]}")
        click.echo(f"{len(rename_list)} files to rename")
        if not yes:
            click.confirm("Do you want to rename the files?", abort=True)
        click.echo("Renaming files")
        count = 0
        for item in rename_list:
            check = rename_file(
                Path(item[0]).joinpath(item[1]), Path(item[0]).joinpath(item[2])
            )
            if check:
                count += 1
                click.echo(f"Renamed: '{item[1]}' -> '{item[2]}'")
            else:
                # Handle the case where file with same name exists
                # Append -000, try once
                new_file_name = Path(item[2]).stem + "-000" + Path(item[2]).suffix
                check_again = rename_file(
                    Path(item[0]).joinpath(item[1]),
                    Path(item[0]).joinpath(new_file_name),
                )
                if check_again:
                    count += 1
                    click.echo(
                        (
                            f"Since the same file name exists '{item[1]}' "
                            f"renamed to '{new_file_name}' instead appending '-000'"
                        )
                    )
                else:
                    click.echo(f"Failed to rename '{item[1]}'")
        click.echo(f"Total {count} files renamed.")
        return
    else:  # if dry_run
        if not rename_list:
            click.echo("No file required to be renamed. Folder clean 😎")
            return
        click.echo("Here is the list of files to rename.")
        for item in rename_list:
            click.echo(f"'{item[1]}' -> '{item[2]}'")
        click.echo(f"{len(rename_list)} files to rename")


def clean_rfqs(folder_name, remove_git=False, dry_run=False):
    "Search for folder name in @rfqs and clean it"
    # Handle case where @rfqs does not exists
    if not Path(RFQ).expanduser().exists():
        click.echo("The folder @rfqs does not exist. Check if you have access.")
        return
    rfqs = Path(RFQ).expanduser()
    folders = []
    for _, dirs, _ in os.walk(rfqs):
        for dir in dirs:
            folders.append(dir)
        dirs.clear()  # To stop at top level folder
        folders = [str(item) for item in folders if str(item).isdigit()]
        folders = sorted(folders, key=lambda x: int(x), reverse=True)

    # Walk files in the second level
    # rename_list = []
    for level in folders:
        for _, dirs, files in os.walk(rfqs / level):
            for dir in dirs:
                if folder_name == dir:
                    start_path = Path(rfqs / level / dir)
                    # Check for .git folder and .gitignore
                    for _, dirs, files in os.walk(start_path):
                        if ".git" in dirs:
                            git_path = Path(rfqs / level / dir / ".git")
                            click.echo(f"Found {git_path}")
                            if remove_git:
                                remove_folder(git_path)
                        if ".gitignore" in files:
                            gitignore_path = Path(rfqs / level / dir / ".gitignore")
                            click.echo(f"Found {gitignore_path}")
                            if remove_git:
                                try:
                                    os.remove(gitignore_path)
                                    click.echo(f"Deleted: {gitignore_path}")
                                except OSError as e:
                                    click.echo(f"Error deleting file: {e}")
                        dirs.clear()  # Stop at top level folder
                    # Now clean folder
                    clean_folder(start_path, dry_run=dry_run)
                    return
            dirs.clear()  # Stop at top level folder
    click.echo(f"{folder_name} cannot be found in {rfqs}")


@click.command()
def setup():
    """
    Setup necessary environment variables and alias.
    """
    # Step 0 — Detect (or ask for) the local SharePoint/OneDrive root folder,
    # since where each machine synced it to isn't guaranteed to match any
    # previously-seen layout.
    detected = load_configured_root() or find_legacy_root() or search_for_root()

    if detected is not None:
        click.echo(f"Detected SharePoint/OneDrive root: {detected}")
        if not click.confirm("Use this folder?", default=True):
            detected = None

    while detected is None:
        manual = click.prompt(
            "Enter the path to your local 'Bid Proposal' SharePoint/OneDrive "
            "folder (the one containing @rfqs, @tools, etc.)"
        )
        candidate = Path(manual).expanduser()
        if (candidate / "@rfqs").is_dir():
            detected = candidate
        else:
            click.echo(f"No '@rfqs' folder found under {candidate}. Try again.")

    save_configured_root(detected)
    click.echo(f"Saved root folder to {BID_CONFIG_FILE}")

    global RFQ, HO, CO, DOCS, TOOLS, BID_ALIAS
    RFQ = str(detected / "@rfqs") + "/"
    HO = str(detected / "@handover") + "/"
    CO = str(detected / "@costing") + "/"
    DOCS = str(detected / "@docs") + "/"
    TOOLS = str(detected / "@tools") + "/"
    BID_ALIAS = f"alias bid=\"uv run --quiet '{(detected / '@tools' / 'bid.py').resolve()}'\""

    if platform.system() == "Linux":
        pass
    elif platform.system() == "Windows":
        # Step 1 — Create .managed_python folder
        managed_python = Path.home() / ".managed_python"
        managed_python.mkdir(exist_ok=True)
        click.echo(f"Created {managed_python}")

        # Step 1b — Redirect UV cache and temp out of AppData to avoid endpoint-security blocks
        bashrc = Path.home() / ".bashrc"
        existing = bashrc.read_text() if bashrc.exists() else ""
        uv_exports = {
            "UV_CACHE_DIR": ('export UV_CACHE_DIR="$HOME/uv-cache"', "uv-cache"),
            "UV_TEMP_DIR":  ('export UV_TEMP_DIR="$HOME/uv-temp"',  "uv-temp"),
        }
        added = []
        for key, (line, dirname) in uv_exports.items():
            (Path.home() / dirname).mkdir(exist_ok=True)
            if key not in existing:
                with open(bashrc, "a") as f:
                    f.write(f"\n{line}\n")
                added.append(key)

        if added:
            click.echo(f"Added to {bashrc}: {', '.join(added)}")
        else:
            click.echo("UV_CACHE_DIR and UV_TEMP_DIR already set in .bashrc, skipping.")

        # Step 2 — Copy pyproject.toml from @tools (use script's own directory)
        tools_path = Path(__file__).parent
        shutil.copy2(tools_path / "pyproject.toml", managed_python / "pyproject.toml")
        click.echo("Copied pyproject.toml to .managed_python.")

        # Step 3 — Run uv sync (skip if venv already exists)
        # If a wheels/ folder exists next to bid.py, use --find-links so packages
        # like pywin32 are sourced locally, bypassing endpoint-security blocks on
        # temp-file operations during download.
        venv_python = managed_python / ".venv" / "Scripts" / "python.exe"
        if venv_python.exists():
            click.echo("Virtual environment already exists, skipping uv sync.")
        else:
            click.echo("Running uv sync...")
            wheels_dir = tools_path / "wheels"
            sync_cmd = ["uv", "sync"]
            if wheels_dir.is_dir():
                sync_cmd += ["--find-links", str(wheels_dir)]
                click.echo(f"Using local wheels from {wheels_dir}")
            subprocess.run(sync_cmd, cwd=str(managed_python), check=True)
            click.echo("uv sync complete.")

        # Step 4 — Add .venv/Scripts Python to user PATH (top priority)
        python_path = str(managed_python / ".venv" / "Scripts")
        result = subprocess.run(
            [
                "powershell",
                "-c",
                "[Environment]::GetEnvironmentVariable('Path', 'User')",
            ],
            capture_output=True,
            text=True,
        )
        current_path = result.stdout.strip()
        if python_path.lower() not in current_path.lower():
            new_path = python_path + ";" + current_path
            subprocess.run(
                [
                    "powershell",
                    "-c",
                    f"[Environment]::SetEnvironmentVariable('Path', '{new_path}', 'User')",
                ],
                check=True,
            )
            click.echo(f"Added {python_path} to user PATH.")
        else:
            click.echo(f"{python_path} is already in user PATH, skipping.")

        # Check if Excel is running before steps 5 & 6 (both require Excel closed)
        excel_closed = True
        result = subprocess.run(
            ["powershell", "-c", "Get-Process excel -ErrorAction SilentlyContinue"],
            capture_output=True,
            text=True,
        )
        if result.returncode == 0:
            if click.confirm("Excel is running. Close it to continue setup?"):
                subprocess.run(["powershell", "-c", "Stop-Process -Name excel -Force"])
            else:
                click.echo("Skipping xlwings add-in install and PERSONAL.XLSB copy.")
                excel_closed = False

        if excel_closed:
            # Step 5 — Install xlwings add-in
            click.echo("Installing xlwings add-in...")
            subprocess.run(
                ["xlwings", "addin", "install"],
                cwd=str(managed_python),
                check=True,
            )
            click.echo("xlwings add-in installed.")

            # Step 6 — Copy PERSONAL.XLSB to XLSTART
            personal_xlsb_src = tools_path / "PERSONAL.XLSB"
            xlstart = (
                Path.home() / "AppData" / "Roaming" / "Microsoft" / "Excel" / "XLSTART"
            )
            personal_xlsb_dst = xlstart / "PERSONAL.XLSB"
            xlstart.mkdir(parents=True, exist_ok=True)
            shutil.copy2(personal_xlsb_src, personal_xlsb_dst)
            click.echo(f"Copied PERSONAL.XLSB to {xlstart}")

        # Step 7 — Ensure PERSONAL.XLSB opens hidden when Excel starts
        # This is controlled by VBA in PERSONAL.XLSB's ThisWorkbook module:
        #   Private Sub Workbook_Open()
        #       Windows(ThisWorkbook.Name).Visible = False
        #   End Sub
        # No action needed here — the file in @tools is pre-configured.

        # Step 8 — Make .managed_python folder hidden in Windows
        subprocess.run(
            ["attrib", "+H", str(managed_python)],
            check=True,
        )
        click.echo(f"Set {managed_python} as hidden.")

        # Step 9 — Set xlwings interpreter path to .managed_python/.venv python
        xlwings_conf_dir = Path.home() / ".xlwings"
        xlwings_conf_dir.mkdir(exist_ok=True)
        xlwings_conf = xlwings_conf_dir / "xlwings.conf"
        interpreter_path = str(managed_python / ".venv" / "Scripts" / "python.exe")
        pythonpath = str(tools_path).replace("@", "\\@")

        # Step 10 — Set xlwings PYTHONPATH to @tools folder and disable ADD_WORKBOOK_TO_PYTHONPATH
        # xlwings.conf uses CSV format: "KEY","VALUE"
        # Must use newline="" on both read and write to prevent \r\n → \r\r\n
        # double conversion, which causes VBA "Input past end of file" error 62
        import csv

        conf_lines = {}
        if xlwings_conf.exists():
            with open(xlwings_conf, newline="") as f:
                for row in csv.reader(f):
                    if len(row) >= 2:
                        conf_lines[row[0]] = row[1]
        conf_lines["INTERPRETER_WIN"] = interpreter_path
        conf_lines["PYTHONPATH"] = pythonpath
        conf_lines["ADD_WORKBOOK_TO_PYTHONPATH"] = "False"
        with open(xlwings_conf, "w", newline="") as f:
            writer = csv.writer(f, quoting=csv.QUOTE_ALL)
            for k, v in conf_lines.items():
                writer.writerow([k, v])
        click.echo(f"Set xlwings interpreter to {interpreter_path}")
        click.echo(f"Set xlwings PYTHONPATH to {pythonpath}")
        click.echo("Disabled ADD_WORKBOOK_TO_PYTHONPATH.")

        # Step 11 — Copy Excel.officeUI ribbon customization
        # Replace hardcoded XLSTART path in onAction attributes with current user's
        # path (onAction needs the full path for application-level ribbon callbacks)
        office_ui_src = tools_path / "resources" / "Excel.officeUI"
        office_ui_dst = (
            Path.home()
            / "AppData"
            / "Local"
            / "Microsoft"
            / "Office"
            / "Excel.officeUI"
        )
        office_ui_dst.parent.mkdir(parents=True, exist_ok=True)
        content = office_ui_src.read_text(encoding="utf-8")
        user_xlstart = str(
            Path.home() / "AppData" / "Roaming" / "Microsoft" / "Excel" / "XLSTART"
        )
        xlstart_personal = f'{user_xlstart}\\PERSONAL.XLSB'
        content = re.sub(
            r'onAction="[^"]*\\PERSONAL\.XLSB!',
            lambda _: f'onAction="{xlstart_personal}!',
            content,
        )
        office_ui_dst.write_text(content, encoding="utf-8")
        click.echo(f"Copied Excel.officeUI to {office_ui_dst.parent}")

        # Git Bash setup — write .bashrc alias and .minttyrc font config
        try:
            with open(Path.home() / ".bashrc", "w") as f:
                f.write(f"{BID_ALIAS} \n")
            with open(Path.home() / ".minttyrc", "w") as f:
                f.write("FontFamily=Victor Mono\nFontSize=15\n")
            click.echo("Git Bash .bashrc and .minttyrc configured.")
        except PermissionError:
            click.echo("Skipped Git Bash .bashrc/.minttyrc setup (permission denied).")
    elif platform.system() == "Darwin":
        # click.echo(RFQ)
        # click.echo(BID_ALIAS)
        # bid_alias = f"alias bid=\"uv run --quiet {Path(r'~/Jason Electronics Pte Ltd/Bid Proposal - Documents/@tools/bid.py').expanduser().resolve()}\""
        # click.echo(bid_alias)
        # click.echo(Path.home() / ".bash_profile")
        # click.echo(Path.home() / ".bashrc")
        pass
    else:
        pass


@click.command()
def test():
    test = Path("~/Downloads")
    open_with_default_app(test)


@click.command()
@click.argument("xl_file", default="")
@click.option(
    "-w",
    "--width",
    is_flag=True,
    help="Apply smart width only, skip font formatting (based on content, max 80 chars, word wrap)",
)
@click.option(
    "-f",
    "--font-only",
    is_flag=True,
    help="Apply font/size only, skip smart width (sheet view is always reset)",
)
def beautify(xl_file: str, width: bool, font_only: bool) -> None:
    """
    Beautify excel file.

    By default, shows a font template menu first (default: Arial Size 11, or
    select 0 to keep the current font/size), resets sheet view to Normal, then
    applies smart width. Use -w to skip the font prompt entirely and apply smart
    width only. Use -f to apply font/size only, skipping smart width.
    """
    from util.beautify import beautify as _beautify

    ctx = click.Context(_beautify)
    ctx.invoke(_beautify, xl_file=xl_file, width=width, font_only=font_only)


HAZ_REFERENCE_URL = "https://en.wikipedia.org/wiki/Electrical_equipment_in_hazardous_areas"


@click.command()
@click.argument("marking", default="")
@click.option(
    "-r",
    "--reference",
    is_flag=True,
    help="Also open a plain-English reference article in the browser",
)
def haz(marking: str, reference: bool) -> None:
    """
    Explain a hazardous area equipment marking (ATEX/IECEx/Inmetro/NEC-CEC).

    Paste the marking as-is, in any order (e.g. "Ex ib IIC T4 Gb") — it's
    tokenized and re-ordered into canonical form regardless of input order.
    Certification scheme (ATEX/IECEx/Inmetro/NEC-CEC) is inferred from
    certificate numbers, ATEX category prefixes, or NEC/CEC markers found in
    the input; the bare "Ex ..." string is identical across ATEX/IECEx/Inmetro,
    so if none of those markers are present, all three are reported as valid.
    Use -r to also open a plain-English background reference in the browser.
    """
    from util.haz import explain, parse

    if reference:
        click.launch(HAZ_REFERENCE_URL)
        if not marking:
            return

    if not marking:
        marking = click.prompt(
            "Enter the hazardous area marking (e.g. 'Ex ib IIC T4 Gb')"
        )

    result = parse(marking)
    click.echo(explain(result))
    click.echo(f"\nReference: {HAZ_REFERENCE_URL}")


@click.command()
@click.option("-o", "--outline", is_flag=True, help="Add outline to file from filename")
@click.option("-y", "--yes", is_flag=True, help="Answer yes to the current directory")
@click.option(
    "-t", "--toc", is_flag=True, help="Add table of contends in separate page"
)
@click.option(
    "-m",
    "--manifest",
    "use_manifest",
    is_flag=True,
    help="Use manifest file (md/txt) specifying output name and files to combine",
)
@click.option(
    "-c",
    "--create-manifest",
    "create_manifest",
    is_flag=True,
    help="Create manifest.md listing all PDFs recursively (for use with --manifest)",
)
def combine_pdf(outline: bool, toc: bool, yes: bool, use_manifest: bool, create_manifest: bool):
    """
    Combine PDFs in current folder (Alias: cpdf).

    If the combined file already exists, it will remove it first and re-combine.

    With --manifest flag, also searches for PDFs in the @docs SharePoint folder.
    """
    from util.pdfx import combine_pdf as _combine_pdf, create_manifest_file

    if create_manifest:
        create_manifest_file(Path.cwd())
        return

    # Use DOCS as fallback directory when in manifest mode
    docs_path = DOCS if use_manifest else None

    ctx = click.Context(_combine_pdf)
    ctx.invoke(
        _combine_pdf,
        outline=outline,
        toc=toc,
        yes=yes,
        use_manifest=use_manifest,
        docs_path=docs_path,
    )


@click.command()
@click.argument("directory", default="", type=click.Path())
@click.option(
    "-i",
    "--import-file",
    "import_file",
    type=click.Path(exists=True),
    help="Import from SharePoint exported CSV/Excel file",
)
@click.option(
    "-o",
    "--output",
    "output_file",
    type=click.Path(),
    help="Export report to CSV file",
)
@click.option(
    "--api",
    is_flag=True,
    help="Use m365 CLI API (requires setup and admin consent)",
)
@click.option(
    "-f",
    "--fetch",
    "fetch_url",
    type=str,
    help="Fetch from SharePoint URL using browser automation",
)
@click.option(
    "-l",
    "--library",
    default="Documents",
    help="SharePoint library title for --fetch (default: Documents)",
)
@click.option(
    "--folder",
    default="",
    help="Folder path within library for --fetch (e.g., '@docs')",
)
@click.option(
    "--debug",
    is_flag=True,
    help="Debug mode: show browser window for --fetch",
)
@click.option(
    "--month",
    "filter_month",
    type=str,
    default=None,
    help="Filter by month: YYYY-MM or range YYYY-MM:YYYY-MM. Default: current month",
)
@click.option(
    "--all-time",
    "all_time",
    is_flag=True,
    help="Show all data without time filtering",
)
@click.option(
    "--person",
    "filter_person",
    type=str,
    default=None,
    help="Filter to specific person. Use 'all' for everyone",
)
def audit(
    directory: str,
    import_file: str | None,
    output_file: str | None,
    api: bool,
    fetch_url: str | None,
    library: str,
    folder: str,
    debug: bool,
    filter_month: str | None,
    all_time: bool,
    filter_person: str | None,
):
    """
    Audit folder to track file contributions.

    \b
    Default audits @docs folder. For full author info, use --fetch or --import-file.

    \b
    Examples:
      bid audit -f URL --folder "@docs"                    # Current month, interactive person
      bid audit -f URL --folder "@docs" --person all       # Current month, all people
      bid audit -f URL --folder "@docs" --all-time         # All time, interactive person
      bid audit -f URL --folder "@docs" --month 2025-12    # Specific month
    """
    from util.audit import audit as _audit

    ctx = click.Context(_audit)
    ctx.invoke(
        _audit,
        directory=directory,
        import_file=import_file,
        output_file=output_file,
        api=api,
        fetch_url=fetch_url,
        library=library,
        folder=folder,
        debug=debug,
        filter_month=filter_month,
        all_time=all_time,
        filter_person=filter_person,
    )


@click.command()
@click.argument("folder_name", default="")
def vo(folder_name: str) -> None:
    """
    Create VO (Variation Order) folder structure under an existing project.

    Searches for the project folder in @rfqs and creates a new VO subfolder
    with the standard folder structure.
    """
    # Handle case where @rfqs does not exist
    if not Path(RFQ).expanduser().exists():
        click.echo("The folder @rfqs does not exist. Check if you have access.")
        return

    # Get project folder name/job code
    if folder_name == "":
        folder_name = click.prompt("Please enter project folder name or job code")

    # Search for matching folders
    matches = find_project_folder(folder_name)

    if not matches:
        click.echo(f"No project folder found matching '{folder_name}'")
        return

    # Handle multiple matches
    if len(matches) == 1:
        project_path, year = matches[0]
    else:
        click.echo("Multiple folders found:")
        for i, (path, year) in enumerate(matches, 1):
            click.echo(f"  {i}. {path.name} ({year})")

        choice = click.prompt(
            "Select folder number",
            type=click.IntRange(1, len(matches)),
        )
        project_path, year = matches[choice - 1]

    # Confirm with user
    click.echo(f"Found: {project_path.name} ({year})")
    if not click.confirm("Use this folder?", default=True):
        click.echo("Aborted.")
        return

    # Find or create 07-VO folder
    vo_parent = project_path / "07-VO"
    vo_parent.mkdir(exist_ok=True)

    # Clean up legacy empty 00-Arc folder if exists
    legacy_arc = vo_parent / "00-Arc"
    if legacy_arc.exists() and legacy_arc.is_dir() and not any(legacy_arc.iterdir()):
        try:
            legacy_arc.rmdir()
            click.echo("Removed empty legacy folder: 07-VO/00-Arc")
        except OSError as e:
            click.echo(f"Warning: could not remove legacy folder 07-VO/00-Arc: {e}")

    # List existing VO folders
    existing_vos = sorted(
        [
            f.name
            for f in vo_parent.iterdir()
            if f.is_dir() and re.match(r"^\d{2}-VO\b", f.name)
        ]
    )
    if existing_vos:
        click.echo("Existing VO folders:")
        for vo_name_existing in existing_vos:
            click.echo(f"  {vo_name_existing}")
    else:
        click.echo("No existing VO folders.")

    # Get next VO number
    vo_number = get_next_vo_number(vo_parent)

    # Get VO name with explanation
    click.echo(f"New folder will be named: {vo_number:02d}-VO <your input>")
    vo_name = click.prompt("Please enter VO name")
    vo_name = vo_name.strip().upper()

    vo_folder_name = f"{vo_number:02d}-VO {vo_name}"
    vo_path = vo_parent / vo_folder_name

    if vo_path.exists():
        click.echo(f"Folder '{vo_folder_name}' already exists.")
        return

    # Create the VO folder and structure
    click.echo(f"Creating: 07-VO/{vo_folder_name}")
    vo_path.mkdir()
    create_vo_structure(vo_path)
    click.echo("Created folder structure successfully.")

    # Create new commercial Proposal
    if click.confirm("Do you want to create a new Commercial Proposal?"):
        from util import excelx

        version = click.prompt("Version No, default:", default="R0", show_default=True)
        version = str(version).upper()

        # VO number prefix (e.g., "V1" for 01-VO)
        vo_prefix = f"V{vo_number}"

        template_folder = (
            Path(RFQ).expanduser().parent.absolute().resolve() / "@tools/resources"
        )
        template = "Template.xlsx"
        commercial_folder = vo_path / "01-Commercial"

        # Filename: "<project_name> <vo_name> V1-R0.xlsx"
        commercial_file = f"{project_path.name} {vo_name} {vo_prefix}-{version}.xlsx"

        # Jobcode: "J12789 V1"
        jobcode = f"{project_path.name.split()[0]} {vo_prefix}"

        excelx.create_excel_from_template(
            template_folder,
            template,
            commercial_folder,
            commercial_file,
            jobcode,
            version,
        )

    # Ask to open folder
    if click.confirm("Do you want to open the VO folder?", default=True):
        open_with_default_app(vo_path)


@click.command()
@click.argument("folder_name", default="")
def ho(folder_name: str) -> None:
    """
    Handover project folders from @rfqs to @handover.

    Syncs project or VO folders for handover after successful bidding.
    """
    # Handle case where @rfqs or @handover does not exist
    if not Path(RFQ).expanduser().exists():
        click.echo("The folder @rfqs does not exist. Check if you have access.")
        return

    if not Path(HO).expanduser().exists():
        click.echo("The folder @handover does not exist. Check if you have access.")
        return

    # Get project folder name/job code
    if folder_name == "":
        folder_name = click.prompt("Please enter project folder name or job code")

    # Search for matching folders
    matches = find_project_folder(folder_name)

    if not matches:
        click.echo(f"No project folder found matching '{folder_name}'")
        return

    # Handle multiple matches
    if len(matches) == 1:
        project_path, year = matches[0]
    else:
        click.echo("Multiple folders found:")
        for i, (path, year) in enumerate(matches, 1):
            click.echo(f"  {i}. {path.name} ({year})")

        choice = click.prompt(
            "Select folder number",
            type=click.IntRange(1, len(matches)),
        )
        project_path, year = matches[choice - 1]

    # Confirm with user
    click.echo(f"Found: {project_path.name} ({year})")
    if not click.confirm("Use this folder?", default=True):
        click.echo("Aborted.")
        return

    # Get handover candidates
    candidates = get_handover_candidates(project_path)

    if len(candidates) == 1:
        # Only main folder available
        selected_name, source_path = candidates[0]
        click.echo("Handover candidate: 00-MAIN (Main Project)")
        if not click.confirm("Proceed with this folder?", default=True):
            click.echo("Aborted.")
            return
    else:
        click.echo("Handover candidates:")
        for i, (name, _) in enumerate(candidates, 1):
            label = "(Main Project)" if name == "00-MAIN" else ""
            click.echo(f"  {i}. {name} {label}")

        choice = click.prompt(
            "Select folder to handover",
            type=click.IntRange(1, len(candidates)),
        )
        selected_name, source_path = candidates[choice - 1]

    # Prepare destination in @handover
    handover_root = Path(HO).expanduser()
    project_dest = handover_root / project_path.name
    dest_path = project_dest / selected_name

    # Check for legacy folder structure
    if dest_path.exists() and not is_conforming_handover_folder(dest_path):
        click.echo("\nWarning: Destination folder exists with legacy structure:")
        click.echo(f"  {dest_path}")
        click.echo("Syncing may override existing content.")
        if not click.confirm("Do you want to continue?", default=False):
            click.echo("Aborted.")
            return

    click.echo(f"\nSyncing to: {dest_path}")

    # Perform the sync
    perform_handover_sync(source_path, dest_path)

    click.echo("\nHandover sync complete.")
    click.echo("NOTE: Please update 05-Cost folder manually.")

    # Ask to open folder
    if click.confirm("Do you want to open the handover folder?", default=True):
        open_with_default_app(dest_path)


@click.command()
@click.argument("folder_name", default="")
def co(folder_name: str) -> None:
    """
    Create costing folder structure in @costing for a project.

    Creates folder for manual placement of costing files after successful bidding.
    """
    # Handle case where @rfqs or @costing does not exist
    if not Path(RFQ).expanduser().exists():
        click.echo("The folder @rfqs does not exist. Check if you have access.")
        return

    if not Path(CO).expanduser().exists():
        click.echo("The folder @costing does not exist. Check if you have access.")
        return

    # Get project folder name/job code
    if folder_name == "":
        folder_name = click.prompt("Please enter project folder name or job code")

    # Search for matching folders
    matches = find_project_folder(folder_name)

    if not matches:
        click.echo(f"No project folder found matching '{folder_name}'")
        return

    # Handle multiple matches
    if len(matches) == 1:
        project_path, year = matches[0]
    else:
        click.echo("Multiple folders found:")
        for i, (path, year) in enumerate(matches, 1):
            click.echo(f"  {i}. {path.name} ({year})")

        choice = click.prompt(
            "Select folder number",
            type=click.IntRange(1, len(matches)),
        )
        project_path, year = matches[choice - 1]

    # Confirm with user
    click.echo(f"Found: {project_path.name} ({year})")
    if not click.confirm("Use this folder?", default=True):
        click.echo("Aborted.")
        return

    # Get costing candidates (same as handover candidates)
    candidates = get_handover_candidates(project_path)

    if len(candidates) == 1:
        # Only main folder available
        selected_name, _ = candidates[0]
        click.echo("Costing candidate: 00-MAIN (Main Project)")
        if not click.confirm("Proceed with this folder?", default=True):
            click.echo("Aborted.")
            return
    else:
        click.echo("Costing candidates:")
        for i, (name, _) in enumerate(candidates, 1):
            label = "(Main Project)" if name == "00-MAIN" else ""
            click.echo(f"  {i}. {name} {label}")

        choice = click.prompt(
            "Select folder for costing",
            type=click.IntRange(1, len(candidates)),
        )
        selected_name, _ = candidates[choice - 1]

    # Prepare destination in @costing
    costing_root = Path(CO).expanduser()
    project_dest = costing_root / project_path.name
    dest_path = project_dest / selected_name

    # Create the folder
    if dest_path.exists():
        click.echo(f"Folder already exists: {dest_path}")
    else:
        dest_path.mkdir(parents=True, exist_ok=True)
        click.echo(f"\nCreated: {dest_path}")

    click.echo("Please copy costing files manually to this folder.")

    # Ask to open folder
    if click.confirm("Do you want to open the costing folder?", default=True):
        open_with_default_app(dest_path)


# ── Rate calculation helpers ──────────────────────────────────────────────────

def _ceil_to(value: float, n: int) -> int:
    return math.ceil(value / n) * n


def _round_to(value: float, n: int) -> int:
    return round(value / n) * n


def _fmt_rate(value: object) -> str:
    if isinstance(value, str):
        return value
    return f"{int(value):,}"


def _calc_standard(day: float, mode: str) -> dict:
    # Formulas verified against 6 data points (MODEC 2025, MODEC 2026, HOS 2026).
    # OT = ceil_to_5(day / 7.5)  ← 4/3 × of 10-hr hourly rate
    # Standby = round_to_25(day × 0.73)
    ot = _ceil_to(day / 7.5, 5)
    standby = _round_to(day * 0.73, 25)
    sun_ph: int | str = ot if mode == "onshore" else "N/A"
    return {"day": int(day), "ot": ot, "sun_ph": sun_ph, "standby": standby}


def _calc_seatrium(day: float, mode: str) -> dict:
    # Calibrated from Seatrium 2026 rates.
    # OT = ceil_to_5(day × 0.15)  ← 1.5 × of 10-hr hourly rate
    # Onshore standby: 80% (SGD basis)
    ot = _ceil_to(day * 0.15, 5)
    if mode == "onshore":
        sun_ph_day = _ceil_to(day * 1.5, 50)
        standby = _round_to(day * 0.80, 5)
        return {
            "day": int(day), "ot": ot,
            "sun_ph_day": sun_ph_day, "sun_ph": ot,
            "standby": standby,
        }
    else:
        standby = _round_to(day * 0.82, 50)
        return {"day": int(day), "ot": ot, "standby": standby}


# JEN Engineer only -- direct instruction, 2026-12-07: not meaningful for a Specialist's day
# rate, which is priced as a package rather than something ever billed by the hour. Ceil (not
# round-to-nearest) is load-bearing: day rate 925 / 10 hrs = 92.5, exactly on a nearest-5 tie --
# rounding DOWN there (e.g. day rate 923 -> 92.3 -> nearest-5 90) would let hourly x shift hours
# undershoot the day rate, which the day rate is supposed to be the floor for. Ceiling guarantees
# normal_hourly x shift_hours is never less than day rate, for any day rate. Also keeps the
# cross-language tallying this whole rates investigation was about -- math.ceil/Math.ceil agree
# on every input, unlike Python's round() (banker's rounding) vs JS's Math.round() (always up on
# .5), which would silently disagree at exactly these tie values if we'd used round-to-nearest.
def _calc_normal_hourly(day: float, mode: str) -> int:
    hours = 10 if mode == "onshore" else 12
    return _ceil_to(day / hours, 5)


def _print_rate_rows(rows: list[tuple[str, object, str | None]], indent: int = 4) -> None:
    pad = " " * indent
    w = max(len(k) for k, *_ in rows)
    for key, val, note in rows:
        note_str = f"  ({note})" if note else ""
        click.echo(f"{pad}{key:<{w}}  {_fmt_rate(val):>8}{note_str}")


def _print_std_section(mode: str, rates: dict, designation: str) -> None:
    label = "ONSHORE" if mode == "onshore" else "OFFSHORE"
    hours = 10 if mode == "onshore" else 12
    desc = f"Mon-Sat, {hours} hrs/day" if mode == "onshore" else f"Mon-Sun, {hours} hrs/day"
    hourly = f"{round(rates['day'] / hours, 1):g}/hr"
    click.echo(f"{label}  ·  {designation}  ({desc})")
    click.echo()
    rows: list[tuple[str, object, str | None]] = [("Day Rate", rates["day"], hourly)]
    # JEN Engineer only (see _calc_normal_hourly's own comment for why) -- absent for specialist
    # tiers, which never set this key.
    if "normal_hourly" in rates:
        rows.append(("Normal/hr", rates["normal_hourly"], None))
    rows += [
        ("OT/hr",     rates["ot"],      "×4/3"),
        ("Sun/PH/hr", rates["sun_ph"],  None),
        ("Standby",   rates["standby"], None),
    ]
    _print_rate_rows(rows)
    click.echo()


def _print_seatrium_section(mode: str, rates: dict, designation: str, usd_rate: float | None = None) -> None:
    label = "ONSHORE" if mode == "onshore" else "OFFSHORE"
    hours = 10 if mode == "onshore" else 12
    desc = f"Mon-Sat, {hours} hrs/day" if mode == "onshore" else f"Mon-Sun, {hours} hrs/day"
    hourly = f"{round(rates['day'] / hours, 1):g}/hr"
    click.echo(f"{label}  ·  {designation}  ({desc})")
    click.echo()
    # JEN Engineer only (see _calc_normal_hourly's own comment for why) -- absent for specialist
    # tiers, which never set this key.
    normal_row: list[tuple[str, object, str | None]] = (
        [("Normal/hr", rates["normal_hourly"], None)] if "normal_hourly" in rates else []
    )
    if mode == "onshore":
        ph_hourly = f"{_ceil_to(rates['sun_ph_day'] / hours, 5)}/hr"
        rows: list[tuple[str, object, str | None]] = [
            ("Day Rate",        rates["day"],         hourly),
            *normal_row,
            ("OT/hr",           rates["ot"],          "×3/2"),
            ("Sun/PH Day Rate", rates["sun_ph_day"],  ph_hourly),
            ("Sun/PH hr",       rates["sun_ph"],      None),
            ("Standby",         rates["standby"],     None),
        ]
    else:
        rows = [
            ("Day Rate", rates["day"],     hourly),
            *normal_row,
            ("OT/hr",    rates["ot"],      "×3/2"),
            ("Standby",  rates["standby"], None),
        ]
    if usd_rate:
        # USD column must be self-consistent with hote's own rate-sheet autofill, which applies
        # these exact percentage formulas flat to whatever Day Rate figure is typed -- no further
        # FX step. Converting each row independently from SGD (the old approach) rounds every
        # field separately and drifts from that flat math (confirmed 2026-12-04: SGD 3,400 onshore
        # standard gave OT/Standby/Sun-PH-Day of 400/2,100/3,800 that way, vs hote's 390/2,080/3,900
        # when 2,600 was typed into hote directly). Converting only the Day Rate, then re-running
        # _calc_seatrium on that USD figure, reproduces hote's numbers exactly -- so copying this
        # column's Day Rate into hote and letting hote autofill the rest always tallies.
        usd_day = _ceil_to(rates["day"] / usd_rate, 100)
        usd_rates = _calc_seatrium(usd_day, mode)
        if "normal_hourly" in rates:
            usd_rates["normal_hourly"] = _ceil_to(usd_day / hours, 5)
        label_to_key = {
            "Day Rate": "day", "OT/hr": "ot", "Standby": "standby",
            "Sun/PH Day Rate": "sun_ph_day", "Sun/PH hr": "sun_ph", "Normal/hr": "normal_hourly",
        }
        usd_rows = {lbl: usd_rates[label_to_key[lbl]] for lbl, *_ in rows}
        w = max(len(r[0]) for r in rows)
        click.echo(f"    {'':>{w}}  {'SGD':>8}   {'USD':>8}")
        for lbl, sgd, note in rows:
            usd = usd_rows[lbl]
            note_str = f"  ({note})" if note else ""
            click.echo(f"    {lbl:<{w}}  {_fmt_rate(sgd):>8}   {_fmt_rate(usd):>8}{note_str}")
    else:
        _print_rate_rows(rows)
    click.echo()


# ── Markdown export helpers ───────────────────────────────────────────────────

_MD_FILE = "man-day-rates.md"


def _calc_valid_date(val: str, publish: "date") -> "date":
    from datetime import date
    import calendar, re as _re
    if _re.fullmatch(r"\d+", val):
        n = int(val)
        target_year  = publish.year + n
        target_month = publish.month
        last_day     = calendar.monthrange(target_year, target_month)[1]
        return date(target_year, target_month, last_day)
    return date.fromisoformat(val)


def _fmt_date(d: "date") -> str:
    return f"{d.day} {d.strftime('%B %Y')}"


def _rates_for_currency(rates: dict, currency: str, usd_rate: float, usd_round: int) -> dict:
    """Convert a specialist rates dict (always SGD-denominated, from _calc_seatrium
    -- the only caller feeds this one of those) to USD if requested. Converts
    only the Day Rate, then re-runs _calc_seatrium flat on that USD figure for
    the rest -- same reasoning as _print_seatrium_section's own USD column
    (see its comment): converting every field independently from SGD rounds
    each one separately and drifts from hote's flat-on-whatever's-typed
    autofill, which is what these man-day-rates.md figures are meant to tally
    with. No-op for SGD, the native currency."""
    if currency != "USD":
        return rates
    mode = "onshore" if "sun_ph_day" in rates else "offshore"
    usd_day = _ceil_to(rates["day"] / usd_rate, usd_round)
    return _calc_seatrium(usd_day, mode)


def _md_legend() -> str:
    return "\n".join([
        "## Legend",
        "",
        "- **Normal/hr**: Straight hourly rate (Day Rate ÷ shift hours) — JEN Engineer only",
        "- **OT/hr**: Overtime hourly rate",
        "- **Standby**: Day rate when engineer is on standby (not actively working)",
        "- **Mob**: Mobilisation — travel, accommodation and allowances to deploy an engineer to site",
        "- **Demob**: Demobilisation — return trip costs",
        "- **Mob/Demob**: Combined mobilisation and demobilisation (Mob + Demob)",
        "- **Sun/PH hr**: Sunday and Public Holiday hourly rate — applicable to onshore only",
    ])


def _md_header(publish: "date", valid_until: "date | None", caveat: bool) -> str:
    import json
    meta = {
        "date": publish.isoformat(),
        "valid_until": valid_until.isoformat() if valid_until else None,
        "caveat": caveat,
    }
    lines = [
        f"<!-- meta:header {json.dumps(meta, separators=(',', ':'))} -->",
        "# COMMISSIONING RATES",
        "",
        f"- *Date: {_fmt_date(publish)}*",
        "- *All prices quoted are exclusive of applicable taxes.*",
    ]
    if valid_until:
        lines.append(f"- *Rates are valid until {_fmt_date(valid_until)}.*")
        if caveat:
            lines.append(
                f"- *Rates are subject to review should project commencement be delayed "
                f"beyond {_fmt_date(valid_until)}.*"
            )
    return "\n".join(lines)


def _write_md_section(section_id: str, content: str) -> None:
    """Upsert a named section in man-day-rates.md in the current directory."""
    import re
    outfile   = Path(_MD_FILE)
    open_tag  = f"<!-- section:{section_id} -->"
    close_tag = f"<!-- /section:{section_id} -->"
    block     = f"{open_tag}\n{content}\n{close_tag}\n"
    if outfile.exists():
        text = outfile.read_text(encoding="utf-8")
        pattern = re.compile(
            rf"{re.escape(open_tag)}.*?{re.escape(close_tag)}\n?",
            re.DOTALL,
        )
        new_text = pattern.sub(block, text) if pattern.search(text) else text.rstrip("\n") + "\n\n" + block
    else:
        new_text = block
    outfile.write_text(new_text, encoding="utf-8")
    if section_id not in ("header", "legend"):
        click.echo(f"  → {_MD_FILE}  [{section_id}]")


def _read_section_meta(section_id: str) -> "dict | None":
    """Read the stored rate metadata from a section's hidden meta comment."""
    import json, re
    outfile = Path(_MD_FILE)
    if not outfile.exists():
        return None
    text = outfile.read_text(encoding="utf-8")
    m = re.search(
        rf"<!-- section:{re.escape(section_id)} -->.*?<!-- meta:{re.escape(section_id)} ({{.*?}}) -->",
        text, re.DOTALL,
    )
    return json.loads(m.group(1)) if m else None


def _resolve_header_args(
    md_valid: "str | None", md_caveat: bool, md_date: "str | None"
) -> "tuple[date, date | None, bool]":
    """Resolve (publish_date, valid_until, caveat) for the header.

    bid rate --md rewrites the ENTIRE header on every call, so a later call
    that omits --valid/--date would otherwise silently wipe out whatever an
    earlier call had set (e.g. running `bid rate --specialist ... --md` to
    add a designation, without repeating --valid, used to erase the
    validity line the first `bid rate --md` call had written). Inherit from
    the header's own stored meta when this call doesn't explicitly override.
    """
    from datetime import date
    existing = _read_section_meta("header")

    if md_date:
        publish_dt = date.fromisoformat(md_date)
    elif existing and existing.get("date"):
        publish_dt = date.fromisoformat(existing["date"])
    else:
        publish_dt = date.today()

    if md_valid:
        valid_dt = _calc_valid_date(md_valid, publish_dt)
        caveat = md_caveat
    elif existing and existing.get("valid_until"):
        valid_dt = date.fromisoformat(existing["valid_until"])
        caveat = existing.get("caveat", False)
    else:
        valid_dt = None
        caveat = False

    return publish_dt, valid_dt, caveat


def _resolve_md_currency(mode: str, md_currency: "str | None") -> str:
    """Resolve --md output currency for a section (onshore/offshore).

    bid rate --specialist ... --md defaulted to SGD whenever --currency was
    omitted, even when the section already existed with USD stored — unlike
    bid mob --md, which already inherits correctly. Inherit from the
    section's own stored meta when this call doesn't explicitly override.
    """
    if md_currency:
        return md_currency.upper()
    existing = _read_section_meta(mode)
    return existing["currency"] if existing else "SGD"


_MD_RATE_HEADING = "### Rates"
_MD_MOB_HEADING = "### Mobilisation / Demobilisation"


def _find_subtable_span(body: str, subheading: str) -> "tuple[int, int] | None":
    """Byte span of the table area under `subheading` within `body`: from just
    after the heading line to the next '### ' heading or end of body."""
    idx = body.find(subheading)
    if idx == -1:
        return None
    start = idx + len(subheading)
    next_heading = body.find("\n### ", start)
    end = next_heading if next_heading != -1 else len(body)
    return start, end


def _upsert_subtable_row(section_id: str, subheading: str, key_regex: str, row: str) -> bool:
    """Add or replace a row (matched by `key_regex`, e.g. an escaped leading
    `\\| SG \\| JEN Engineer \\|`) inside the sub-table under `subheading`
    within a section."""
    import re
    outfile = Path(_MD_FILE)
    if not outfile.exists():
        return False
    text      = outfile.read_text(encoding="utf-8")
    open_tag  = f"<!-- section:{section_id} -->"
    close_tag = f"<!-- /section:{section_id} -->"
    sec_start = text.find(open_tag)
    sec_end   = text.find(close_tag)
    if sec_start == -1 or sec_end == -1:
        return False
    section_body = text[sec_start : sec_end + len(close_tag)]
    span = _find_subtable_span(section_body, subheading)
    if span is None:
        return False
    sub_start, sub_end = span
    sub     = section_body[sub_start:sub_end]
    row_pat = re.compile(rf"^{key_regex}.*\n?", re.MULTILINE)
    if row_pat.search(sub):
        new_sub = row_pat.sub(row + "\n", sub)
    else:
        # Insert after the last table row (line starting with |)
        matches = list(re.finditer(r"^\|.*\n?", sub, re.MULTILINE))
        if matches:
            insert_at = matches[-1].end()
            new_sub   = sub[:insert_at] + row + "\n" + sub[insert_at:]
        else:
            new_sub = sub.rstrip("\n") + "\n" + row + "\n"
    new_section_body = section_body[:sub_start] + new_sub + section_body[sub_end:]
    outfile.write_text(
        text[:sec_start] + new_section_body + text[sec_end + len(close_tag) :], encoding="utf-8"
    )
    return True


def _upsert_rate_row(section_id: str, designation: str, row: str) -> bool:
    """Add or replace a row (keyed by Designation only — rate never varies by
    location) inside a section's Rates sub-table."""
    import re
    return _upsert_subtable_row(
        section_id, _MD_RATE_HEADING, rf"\| {re.escape(designation)} \|", row
    )


def _upsert_mob_row(section_id: str, loc: str, designation: str, row: str) -> bool:
    """Add or replace a row (keyed by Location-or-haul-tier + Designation)
    inside a section's Mobilisation / Demobilisation sub-table."""
    import re
    return _upsert_subtable_row(
        section_id, _MD_MOB_HEADING, rf"\| {re.escape(loc)} \| {re.escape(designation)} \|", row
    )


def _upsert_specialist_mob_row(
    section_id: str, designation: str, country_code: str, is_long: bool,
    short_haul: list, mob_val: float,
) -> bool:
    """Merge `country_code` into the existing same-haul-tier row for
    `designation` (Location shown as the actual accumulated country codes,
    in the order they were added — e.g. "NL, DE" if NL was run first —
    rather than a "Long-haul"/"Short-haul" label the client has no context
    for), or insert a new row if no same-tier row exists yet for this
    designation."""
    import re
    outfile = Path(_MD_FILE)
    if not outfile.exists():
        return False
    text      = outfile.read_text(encoding="utf-8")
    open_tag  = f"<!-- section:{section_id} -->"
    close_tag = f"<!-- /section:{section_id} -->"
    sec_start = text.find(open_tag)
    sec_end   = text.find(close_tag)
    if sec_start == -1 or sec_end == -1:
        return False
    section_body = text[sec_start : sec_end + len(close_tag)]
    span = _find_subtable_span(section_body, _MD_MOB_HEADING)
    if span is None:
        return False
    sub_start, sub_end = span
    sub = section_body[sub_start:sub_end]

    def _row_text(locs: list) -> str:
        loc_str = ", ".join(locs)
        return (f"| {loc_str} | {designation} |"
                f" {_fmt_rate(mob_val)} | {_fmt_rate(mob_val)} |"
                f" {_fmt_rate(mob_val * 2)} |")

    row_pat = re.compile(rf"^\| ([^|]+) \| {re.escape(designation)} \|.*\n?", re.MULTILINE)
    new_sub = sub
    merged  = False
    for m in row_pat.finditer(sub):
        existing = [c.strip() for c in m.group(1).split(",")]
        existing_is_long = existing[0].upper() not in short_haul
        if existing_is_long == is_long:
            if country_code not in existing:
                existing.append(country_code)
            new_sub = new_sub[: m.start()] + _row_text(existing) + "\n" + new_sub[m.end() :]
            merged = True
            break
    if not merged:
        new_row = _row_text([country_code])
        matches = list(re.finditer(r"^\|.*\n?", new_sub, re.MULTILINE))
        if matches:
            insert_at = matches[-1].end()
            new_sub   = new_sub[:insert_at] + new_row + "\n" + new_sub[insert_at:]
        else:
            new_sub = new_sub.rstrip("\n") + "\n" + new_row + "\n"

    new_section_body = section_body[:sub_start] + new_sub + section_body[sub_end:]
    outfile.write_text(
        text[:sec_start] + new_section_body + text[sec_end + len(close_tag) :], encoding="utf-8"
    )
    return True


def _md_onshore(
    rates: dict, designation: str, currency: str, usd_rate: float, usd_round: int,
    seed_mob_sg: bool = False, include_hotel_note: bool = True,
) -> str:
    import json
    day     = rates["day"]
    ot      = rates["ot"]
    standby = rates["standby"]
    sun_ph  = rates.get("sun_ph", "—")
    meta = {
        "currency": currency, "usd_rate": usd_rate, "usd_round": usd_round,
    }
    # Normal/hr is always a column (never conditionally added/omitted) -- a specialist tier's own
    # row just shows "—" in it. Making the column's presence depend on which designation happened
    # to create the table first would mean mixing a JEN row and a Specialist row in the same
    # table produces a column-count mismatch on whichever row didn't define it (confirmed real
    # bug, 2026-12-07, caught by testing a Specialist append into an already-JEN-seeded table).
    normal_hourly = _fmt_rate(rates["normal_hourly"]) if "normal_hourly" in rates else "—"
    header = "| Designation | Day Rate | Normal/hr | OT/hr | Standby | Sun/PH hr |"
    align  = "|:---|---:|---:|---:|---:|---:|"
    row = f"| {designation} | {_fmt_rate(day)} | {normal_hourly} | {_fmt_rate(ot)} | {_fmt_rate(standby)} | {_fmt_rate(sun_ph)} |"
    lines = [
        f"<!-- meta:onshore {json.dumps(meta, separators=(',', ':'))} -->",
        f"## Onshore Rates ({currency})",
        "",
        _MD_RATE_HEADING,
        "",
        header,
        align,
        row,
        "",
        _MD_MOB_HEADING,
        "",
        "| Location | Designation | Mob | Demob | Mob/Demob |",
        "|:---|:---|---:|---:|---:|",
    ]
    if seed_mob_sg:
        lines.append(f"| SG | {designation} | — | — | — |")
    lines += ["", "Onshore working hours: 10 hours per day (Mon–Sat)"]
    if include_hotel_note:
        excess_allowance = 250 if currency != "USD" else _ceil_to(250 / usd_rate, usd_round)
        lines += [
            "",
            f"*Mob/demob rates are based on a minimum 10-working-day deployment per engineer. "
            f"Hotel and daily allowance of {currency} {_fmt_rate(excess_allowance)} per day "
            f"applies for each day exceeding 10 working days.*",
        ]
    return "\n".join(lines)


def _md_offshore(
    rates: dict, designation: str, currency: str, usd_rate: float, usd_round: int,
    seed_mob_sg: bool = False, include_hotel_note: bool = True,
) -> str:
    # include_hotel_note accepted (unused) for call-site symmetry with
    # _md_onshore, which is where the footnote actually lives.
    del include_hotel_note
    import json
    day     = rates["day"]
    ot      = rates["ot"]
    standby = rates["standby"]
    meta = {
        "currency": currency, "usd_rate": usd_rate, "usd_round": usd_round,
    }
    # Normal/hr is always a column -- see _md_onshore's own comment for why it's never
    # conditionally added/omitted (a specialist tier's row just shows "—" in it).
    normal_hourly = _fmt_rate(rates["normal_hourly"]) if "normal_hourly" in rates else "—"
    header = "| Designation | Day Rate | Normal/hr | OT/hr | Standby |"
    align  = "|:---|---:|---:|---:|---:|"
    row = f"| {designation} | {_fmt_rate(day)} | {normal_hourly} | {_fmt_rate(ot)} | {_fmt_rate(standby)} |"
    lines = [
        f"<!-- meta:offshore {json.dumps(meta, separators=(',', ':'))} -->",
        f"## Offshore Rates ({currency})",
        "",
        _MD_RATE_HEADING,
        "",
        header,
        align,
        row,
        "",
        _MD_MOB_HEADING,
        "",
        "| Location | Designation | Mob | Demob | Mob/Demob |",
        "|:---|:---|---:|---:|---:|",
    ]
    if seed_mob_sg:
        lines.append(f"| SG | {designation} | — | — | — |")
    lines += [
        "",
        "Offshore working hours: 12 hours per day (Mon–Sun, all days same rate)",
    ]
    return "\n".join(lines)

# ── End markdown export helpers ───────────────────────────────────────────────


@click.command("rate")
@click.option("--onshore", "onshore_rate", type=float, default=None, metavar="RATE",
              help="Onshore day rate (Mon-Sat, 10 hrs/day)")
@click.option("--offshore", "offshore_rate", type=float, default=None, metavar="RATE",
              help="Offshore day rate (Mon-Sun, 12 hrs/day)")
@click.option("--specialist", "specialist_tier",
              type=click.Choice(["standard", "premium", "super"], case_sensitive=False),
              default=None,
              help="Specialist tier rate card (standard|premium|super)")
@click.option("--name", "specialist_name", default=None, metavar="NAME",
              help='Specialist system designation for --md row (e.g. "PAGA Specialist", "POB Specialist"); '
                   'defaults to "<Tier> Specialist" when omitted')
@click.option("--tiers", "show_tiers", is_flag=True, default=False,
              help="Show specialist tier definitions in SGD/USD/EUR/GBP")
@click.option("--special", is_flag=True,
              help="MODEC/HOS rate structure, ×4/3 OT (default: ×3/2 standard)")
@click.option("--md", "write_md", is_flag=True,
              help="Write selling rates to man-day-rates.md in current directory")
@click.option("--currency", "md_currency",
              type=click.Choice(["SGD", "USD"], case_sensitive=False),
              default=None,
              help="Currency for --md output (default: SGD on first write; inherits the "
                   "already-stored currency on later calls to the same section if omitted)")
@click.option("--valid", "md_valid", default=None, metavar="YEARS|DATE",
              help="Validity period: years from publish date (e.g. 2) or fixed date (YYYY-MM-DD). "
                   "Years snap to last day of publish month. If omitted, inherits whatever "
                   "validity/caveat is already stored in the header from an earlier --md call.")
@click.option("--caveat", "md_caveat", is_flag=True,
              help="Add caveat that rates are subject to review if commencement is delayed (requires --valid)")
@click.option("--date", "md_date", default=None, metavar="YYYY-MM-DD",
              help="Publish date for --md output (default: today on first write; inherits the "
                   "already-stored date on later calls if omitted)")
@click.option("--hotel-note/--no-hotel-note", "include_hotel_note", default=True,
              help="Include/exclude the excess-day hotel & allowance footnote in the Onshore "
                   "section (default: include). Only takes effect when the section is first "
                   "created — has no effect on a later call adding another designation.")
def rate_cmd(
    onshore_rate: float | None,
    offshore_rate: float | None,
    specialist_tier: str | None,
    specialist_name: str | None,
    show_tiers: bool,
    special: bool,
    write_md: bool,
    md_currency: str | None,
    md_valid: str | None,
    md_caveat: bool,
    md_date: str | None,
    include_hotel_note: bool,
) -> None:
    """Calculate OT, Sun/PH, and Standby from a man-day rate.

    \b
    Standard (×3/2 OT):
      bid rate --onshore 1100
      bid rate --offshore 1650
      bid rate --onshore 1100 --offshore 1650

    \b
    MODEC/HOS special rates (×4/3 OT):
      bid rate --onshore 875 --special
      bid rate --offshore 1700 --special

    \b
    Specialist tier overview (thresholds in SGD/USD/EUR/GBP):
      bid rate --tiers

    \b
    Specialist tier rate card (specific tier only):
      bid rate --specialist standard
      bid rate --specialist premium
      bid rate --specialist super

    \b
    Specialist with custom selling rate:
      bid rate --onshore 3500 --specialist super

    \b
    Specialist system row in man-day-rates.md (designation defaults to "<Tier> Specialist"):
      bid rate --specialist premium --name "PAGA Specialist" --md
      bid rate --specialist super --name "POB Specialist" --md
    """
    if show_tiers:
        cfg = _load_mob_config()
        spec = cfg.get("specialist", {})
        tiers = spec["tiers"]
        fx = spec.get("fx", {})
        currencies = ["SGD", "USD", "EUR", "GBP"]
        tier_names = ("standard", "premium", "super")
        w_tier = 10
        w_col = 10
        click.echo("SPECIALIST TIERS  ·  Supplier Day Rate Threshold  (cost figures; use onshore rate, or offshore rate for offshore-only suppliers)")
        click.echo()
        header = f"  {'Tier':<{w_tier}}" + "".join(f"  {c:>{w_col}}" for c in currencies)
        click.echo(header)
        click.echo("  " + "─" * (w_tier + (w_col + 2) * len(currencies)))
        def _thresh(usd_val: float, currency: str) -> float:
            sgd_val = usd_val / fx.get("USD", 1)
            raw = sgd_val * fx.get(currency, 1) if currency != "SGD" else sgd_val
            return math.ceil(raw / 100) * 100

        for t_name in tier_names:
            tier = tiers[t_name]
            usd_max = tier["day_rate_usd_max"]
            if usd_max >= 99999:
                ref = tiers["premium"]["day_rate_usd_max"]
                vals = {c: f"> {_thresh(ref, c):,.0f}" for c in currencies}
            else:
                vals = {c: f"≤ {_thresh(usd_max, c):,.0f}" for c in currencies}
            row = f"  {t_name.title():<{w_tier}}" + "".join(f"  {vals[c]:>{w_col}}" for c in currencies)
            click.echo(row)
        click.echo()

        # Tier differentiation check -- a client-facing gap between adjacent tiers' sell prices
        # is a separate concern from each tier's own margin (both can individually be healthy
        # while sitting too close together, which is exactly what prompted this check: Premium
        # and Super's onshore sell prices were found ~3% apart, 2026-12-17). Flags the gap rather
        # than silently trusting it -- see min_tier_gap_pct's own comment for the fix convention
        # (raise the pricier tier / tighten the cheaper tier's ceiling, never lower the cheaper
        # tier's sell price to manufacture separation).
        min_gap_pct = spec.get("min_tier_gap_pct", 10)
        click.echo(f"TIER DIFFERENTIATION  ·  Onshore / Offshore Sell (USD)  ·  minimum gap {min_gap_pct:g}%")
        click.echo()
        w_amt = 10
        w_gap = 10
        click.echo(f"  {'Tier':<{w_tier}}  {'Onshore':>{w_amt}}  {'Gap':>{w_gap}}  {'Offshore':>{w_amt}}  {'Gap':>{w_gap}}")
        click.echo("  " + "─" * (w_tier + 2 + (w_amt + w_gap + 4) * 2))
        prev_onshore = prev_offshore = None
        flags: list[str] = []
        for t_name in tier_names:
            tier = tiers[t_name]
            onshore = tier["onshore_sell"]
            offshore = tier["offshore_sell"]

            def _gap_cell(curr: float, prev: float | None, label: str) -> str:
                if prev is None:
                    return "—".rjust(w_gap)
                gap_pct = (curr - prev) / prev * 100
                text = f"{gap_pct:+.1f}%"
                if gap_pct < min_gap_pct:
                    text += " ⚠"
                    flags.append(
                        f"{label}: {t_name.title()} is only {gap_pct:.1f}% above the tier below it "
                        f"(minimum {min_gap_pct:g}%)"
                    )
                return text.rjust(w_gap)

            onshore_gap = _gap_cell(onshore, prev_onshore, "Onshore")
            offshore_gap = _gap_cell(offshore, prev_offshore, "Offshore")
            click.echo(
                f"  {t_name.title():<{w_tier}}  {onshore:>{w_amt},.0f}  {onshore_gap}  "
                f"{offshore:>{w_amt},.0f}  {offshore_gap}"
            )
            prev_onshore, prev_offshore = onshore, offshore
        click.echo()
        for f in flags:
            click.echo(f"⚠  {f}")
        if flags:
            click.echo()
        return

    if specialist_tier:
        cfg = _load_mob_config()
        spec = cfg.get("specialist", {})
        tiers = spec["tiers"]
        short_haul = spec.get("short_haul_countries", [])
        has_custom_rate = onshore_rate is not None or offshore_rate is not None

        usd_rate = cfg["defaults"]["usd_exchange_rate"]
        usd_round = cfg["defaults"]["usd_round"]

        def _print_spec_mob(t_name: str, tier: dict) -> None:
            click.echo(f"SELLING PRICE  ·  MOB/DEMOB  ·  Specialist  ·  {t_name.title()}")
            click.echo()
            w = len("Mob/Demob")
            for haul, mob_sgd, note in [
                ("Short-haul", tier["mob_short"], ", ".join(short_haul)),
                ("Long-haul",  tier["mob_long"],  "all other destinations"),
            ]:
                mob_usd = _ceil_to(mob_sgd / usd_rate, usd_round)
                click.echo(f"    {haul}  ({note})")
                click.echo(f"    {'':>{w}}  {'SGD':>8}   {'USD':>8}")
                for lbl, sgd, usd in [("Mob", mob_sgd, mob_usd), ("Demob", mob_sgd, mob_usd), ("Mob/Demob", mob_sgd * 2, mob_usd * 2)]:
                    click.echo(f"    {lbl:<{w}}  {_fmt_rate(sgd):>8}   {_fmt_rate(usd):>8}")
                click.echo()

        tier = tiers[specialist_tier]
        label = f"Specialist  ·  {specialist_tier.title()}"
        usd_rate = cfg["defaults"]["usd_exchange_rate"]
        onshore_sgd = onshore_rate if onshore_rate is not None else _ceil_to(tier["onshore_sell"] * usd_rate, 100)
        offshore_sgd = offshore_rate if offshore_rate is not None else _ceil_to(tier["offshore_sell"] * usd_rate, 100)
        click.echo("SELLING PRICE  (SGD / USD)")
        click.echo()
        rates_by_mode: dict[str, dict] = {}
        for mode, sell in [("onshore", onshore_sgd), ("offshore", offshore_sgd)]:
            rates_by_mode[mode] = _calc_seatrium(sell, mode)
            _print_seatrium_section(mode, rates_by_mode[mode], label, usd_rate=usd_rate)
        _print_spec_mob(specialist_tier, tier)

        if write_md:
            designation = specialist_name or f"{specialist_tier.title()} Specialist"
            usd_round  = cfg["defaults"]["usd_round"]
            publish_dt, valid_dt, resolved_caveat = _resolve_header_args(md_valid, md_caveat, md_date)
            _write_md_section("header", _md_header(publish_dt, valid_dt, resolved_caveat))
            for mode, rates in rates_by_mode.items():
                currency = _resolve_md_currency(mode, md_currency)
                md_rates = _rates_for_currency(rates, currency, usd_rate, usd_round)
                outfile = Path(_MD_FILE)
                has_sec = outfile.exists() and f"<!-- section:{mode} -->" in outfile.read_text(encoding="utf-8")
                if not has_sec:
                    fn = _md_onshore if mode == "onshore" else _md_offshore
                    _write_md_section(
                        mode,
                        fn(
                            md_rates, designation, currency, usd_rate, usd_round,
                            include_hotel_note=include_hotel_note,
                        ),
                    )
                else:
                    # Normal/hr is always a column (see _md_onshore's own comment) -- a
                    # specialist's own row has no such value, shown as "—".
                    if mode == "onshore":
                        sun_ph = md_rates.get("sun_ph", "—")
                        row = (f"| {designation} |"
                               f" {_fmt_rate(md_rates['day'])} | — | {_fmt_rate(md_rates['ot'])} |"
                               f" {_fmt_rate(md_rates['standby'])} | {_fmt_rate(sun_ph)} |")
                    else:
                        row = (f"| {designation} |"
                               f" {_fmt_rate(md_rates['day'])} | — | {_fmt_rate(md_rates['ot'])} |"
                               f" {_fmt_rate(md_rates['standby'])} |")
                    if _upsert_rate_row(mode, designation, row):
                        click.echo(f"  → {_MD_FILE}  [{mode}: {designation}]")
            _write_md_section("legend", _md_legend())
        return

    has_rates = onshore_rate is not None or offshore_rate is not None
    if not has_rates:
        raise click.UsageError("Provide --onshore RATE and/or --offshore RATE, or --specialist TIER.")

    # ── Prepare --md context once before the loop ─────────────────────────────
    if write_md:
        cfg        = _load_mob_config()
        usd_rate   = cfg["defaults"]["usd_exchange_rate"]
        usd_round  = cfg["defaults"]["usd_round"]
        publish_dt, valid_dt, resolved_caveat = _resolve_header_args(md_valid, md_caveat, md_date)
        _write_md_section("header", _md_header(publish_dt, valid_dt, resolved_caveat))

    for mode, day in [("onshore", onshore_rate), ("offshore", offshore_rate)]:
        if day is None:
            continue
        if special:
            rates = _calc_standard(day, mode)
            rates["normal_hourly"] = _calc_normal_hourly(day, mode)
            _print_std_section(mode, rates, "JEN Engineer")
        else:
            rates = _calc_seatrium(day, mode)
            rates["normal_hourly"] = _calc_normal_hourly(day, mode)
            _print_seatrium_section(mode, rates, "JEN Engineer")
        if write_md:
            currency = _resolve_md_currency(mode, md_currency)
            outfile = Path(_MD_FILE)
            has_sec = f"<!-- section:{mode} -->" in outfile.read_text(encoding="utf-8")
            if not has_sec:
                fn = _md_onshore if mode == "onshore" else _md_offshore
                _write_md_section(
                    mode,
                    fn(
                        rates, "JEN Engineer", currency, usd_rate, usd_round,
                        seed_mob_sg=True, include_hotel_note=include_hotel_note,
                    ),
                )
            else:
                if mode == "onshore":
                    sun_ph = rates.get("sun_ph", "—")
                    row = (f"| JEN Engineer |"
                           f" {_fmt_rate(rates['day'])} | {_fmt_rate(rates['normal_hourly'])} |"
                           f" {_fmt_rate(rates['ot'])} |"
                           f" {_fmt_rate(rates['standby'])} | {_fmt_rate(sun_ph)} |")
                else:
                    row = (f"| JEN Engineer |"
                           f" {_fmt_rate(rates['day'])} | {_fmt_rate(rates['normal_hourly'])} |"
                           f" {_fmt_rate(rates['ot'])} |"
                           f" {_fmt_rate(rates['standby'])} |")
                _upsert_rate_row(mode, "JEN Engineer", row)
                click.echo(f"  → {_MD_FILE}  [{mode}: JEN Engineer]")

    # Legend always at the end
    if write_md:
        _write_md_section("legend", _md_legend())


# ── End rate helpers ──────────────────────────────────────────────────────────


# ── Mob/demob helpers ─────────────────────────────────────────────────────────

def _load_mob_config() -> dict:
    config_path = Path(__file__).parent / "util" / "mob_config.toml"
    if not config_path.exists():
        raise click.ClickException(f"Mob config not found: {config_path}")
    with open(config_path, "rb") as f:
        return tomllib.load(f)


@click.command("mob")
@click.argument("country", required=False, metavar="COUNTRY")
@click.option("--batam", is_flag=True, help="Batam deployment (ferry, no visa)")
@click.option("--offshore", is_flag=True, help="Offshore deployment (2 hotel nights only; default: onshore)")
@click.option("--days", "days_override", default=None, type=int, metavar="DAYS",
              help="Override mob period in working days")
@click.option("--buffer", "buffers", nargs=2, multiple=True, metavar="AMOUNT LABEL",
              help="Additional cost item, repeatable (e.g. --buffer 1000 'agent fee')")
@click.option("--specialist", "specialist_tier",
              type=click.Choice(["standard", "premium", "super"], case_sensitive=False),
              default=None,
              help="Specialist mob by tier")
@click.option("--name", "specialist_name", default=None, metavar="NAME",
              help='Specialist system designation for --md row (e.g. "PAGA Specialist", "POB Specialist"); '
                   'defaults to "<Tier> Specialist" when omitted. Keeps specialist rows separate from '
                   '"JEN Engineer" rows at the same location.')
@click.option("--day-rate", "spec_day_rate", type=float, default=None, metavar="RATE",
              help="Supplier day rate for tier classification — use onshore rate; for offshore-only suppliers (e.g. Kongsberg) use their offshore/accommodated rate (use with --currency)")
@click.option("--currency", "spec_currency",
              type=click.Choice(["USD", "SGD", "EUR", "GBP", "NOK", "DKK"], case_sensitive=False),
              default="USD", show_default=True,
              help="Currency of --day-rate")
@click.option("--md", "write_md", is_flag=True,
              help="Write mob/demob selling price to man-day-rates.md in current directory")
@click.option("--md-currency", "mob_md_currency",
              type=click.Choice(["SGD", "USD"], case_sensitive=False),
              default=None,
              help="Currency for --md output; overrides currency stored in man-day-rates.md")
def mob_cmd(
    country: str | None,
    batam: bool,
    offshore: bool,
    days_override: int | None,
    buffers: tuple,
    specialist_tier: str | None,
    specialist_name: str | None,
    spec_day_rate: float | None,
    spec_currency: str,
    write_md: bool,
    mob_md_currency: str | None,
) -> None:
    """Estimate mob/demob lumpsum for engineer or specialist deployment.

    \b
    JEN engineer (SGD, from Singapore):
      bid mob BR
      bid mob BR --offshore
      bid mob --batam
      bid mob US --buffer 1000 "agent fee" --buffer 500 "medical"

    \b
    Specialist (USD, tier-based selling price):
      bid mob --specialist standard
      bid mob --specialist super NA
      bid mob --day-rate 5101 --currency SGD NA

    \b
    Multiple countries in one call (comma-separated, no spaces):
      bid mob NL,DE,SG --md
      bid mob --specialist premium --name "PAGA Specialist" NL,DE,SG --md
    """
    codes = [c.strip().upper() for c in country.split(",") if c.strip()] if country else [None]
    for i, code in enumerate(codes):
        if i > 0:
            click.echo()
        _mob_cmd_one(
            code, batam, offshore, days_override, buffers, specialist_tier,
            specialist_name, spec_day_rate, spec_currency, write_md, mob_md_currency,
        )


def _mob_cmd_one(
    country: str | None,
    batam: bool,
    offshore: bool,
    days_override: int | None,
    buffers: tuple,
    specialist_tier: str | None,
    specialist_name: str | None,
    spec_day_rate: float | None,
    spec_currency: str,
    write_md: bool,
    mob_md_currency: str | None,
) -> None:
    "Single-country worker behind mob_cmd — see mob_cmd for the comma-separated loop."
    # ── Specialist path ───────────────────────────────────────────────────────
    if specialist_tier or spec_day_rate is not None:
        cfg = _load_mob_config()
        spec = cfg.get("specialist", {})
        tiers = spec.get("tiers", {})

        if spec_day_rate is not None:
            fx = spec.get("fx", {})
            usd_rate = cfg["defaults"]["usd_exchange_rate"]
            rate_sgd = spec_day_rate / fx.get(spec_currency.upper(), 1.0)
            rate_usd = rate_sgd / usd_rate
            auto_tier = next(
                n for n in ("standard", "premium", "super")
                if rate_usd <= tiers[n]["day_rate_usd_max"]
            )
            if specialist_tier and specialist_tier != auto_tier:
                click.echo(
                    f"  Note: {spec_currency.upper()} {_fmt_rate(spec_day_rate)}/day"
                    f" → SGD {round(rate_sgd):,}/day"
                    f" → USD {round(rate_usd):,}/day classifies as {auto_tier};"
                    f" using specified {specialist_tier} instead.", err=True
                )
            else:
                specialist_tier = auto_tier
                click.echo(
                    f"  {spec_currency.upper()} {_fmt_rate(spec_day_rate)}/day"
                    f"  →  SGD {round(rate_sgd):,}/day"
                    f"  →  USD {round(rate_usd):,}/day"
                    f"  →  {specialist_tier.title()}"
                )
                click.echo()

        tier = tiers[specialist_tier]
        short_haul = spec.get("short_haul_countries", [])

        if country:
            code = country.upper()
            is_long = code not in short_haul
            haul = "Long-haul" if is_long else "Short-haul"
            mob = tier["mob_long"] if is_long else tier["mob_short"]
            dest = cfg.get("countries", {}).get(code, {}).get("name", code)
            usd_rate = cfg["defaults"]["usd_exchange_rate"]
            usd_round = cfg["defaults"]["usd_round"]
            mob_usd = _ceil_to(mob / usd_rate, usd_round)
            w = len("Mob/Demob")
            click.echo(f"SELLING PRICE  ·  SPECIALIST  ·  {specialist_tier.title()}  ·  {dest}  ({haul})")
            click.echo()
            click.echo(f"    {'':>{w}}  {'SGD':>8}   {'USD':>8}")
            for lbl, sgd, usd in [("Mob", mob, mob_usd), ("Demob", mob, mob_usd), ("Mob/Demob", mob * 2, mob_usd * 2)]:
                click.echo(f"    {lbl:<{w}}  {_fmt_rate(sgd):>8}   {_fmt_rate(usd):>8}")
        else:
            usd_rate = cfg["defaults"]["usd_exchange_rate"]
            usd_round = cfg["defaults"]["usd_round"]
            w = len("Mob/Demob")
            click.echo(f"SELLING PRICE  ·  SPECIALIST  ·  {specialist_tier.title()}")
            click.echo()
            for haul, mob_sgd, note in [
                ("Short-haul", tier["mob_short"], ", ".join(short_haul)),
                ("Long-haul",  tier["mob_long"],  "all other destinations"),
            ]:
                mob_usd = _ceil_to(mob_sgd / usd_rate, usd_round)
                click.echo(f"    {haul}  ({note})")
                click.echo(f"    {'':>{w}}  {'SGD':>8}   {'USD':>8}")
                for lbl, sgd, usd in [("Mob", mob_sgd, mob_usd), ("Demob", mob_sgd, mob_usd), ("Mob/Demob", mob_sgd * 2, mob_usd * 2)]:
                    click.echo(f"    {lbl:<{w}}  {_fmt_rate(sgd):>8}   {_fmt_rate(usd):>8}")
                click.echo()

        if write_md:
            if not country:
                raise click.UsageError("Provide COUNTRY when using --specialist ... --md.")
            designation = specialist_name or f"{specialist_tier.title()} Specialist"
            # Specialists have no fixed home base (unlike JEN Engineer, always
            # ex-Singapore) and mob/demob is tier-based only — so same-haul-tier
            # countries merge onto one row (e.g. NL then DE -> "DE, NL"),
            # avoiding duplicate identical rows. The Location cell shows the
            # actual country codes, not a "Long-haul"/"Short-haul" label the
            # client has no context for.
            for sid in ("onshore", "offshore"):
                meta = _read_section_meta(sid)
                if meta is None:
                    continue
                cur     = mob_md_currency.upper() if mob_md_currency else meta["currency"]
                mob_val = mob_usd if cur == "USD" else mob
                if _upsert_specialist_mob_row(sid, designation, code, is_long, short_haul, mob_val):
                    click.echo(f"  → {_MD_FILE}  [{sid}: {code} / {designation}]")
                else:
                    click.echo(
                        f"  ↓ {_MD_FILE}  [{sid}] not found — run"
                        f' bid rate --specialist {specialist_tier} --name "{designation}" --md first',
                        err=True,
                    )

        click.echo()
        click.echo(f"  → Rate card: bid rate --specialist {specialist_tier}")
        click.echo()
        return
    # ── End specialist path ───────────────────────────────────────────────────

    if not batam and not country:
        raise click.UsageError("Provide COUNTRY or --batam.")
    if batam and country:
        raise click.UsageError("Cannot use both COUNTRY and --batam.")

    cfg = _load_mob_config()
    defaults = cfg["defaults"]
    buf_pct = defaults["airfare_buffer_pct"] / 100
    change_fee = defaults["airfare_change_fee"]
    travel_day_rate = defaults["engineer_travel_day_rate"]
    sg_transport_ow = defaults["sg_transport_one_way"]
    allowance_per_day = defaults["allowance_per_day"]
    buc_gm = defaults["buc_gm_pct"] / 100
    selling_gm = defaults["selling_gm_pct"] / 100
    usd_rate = defaults["usd_exchange_rate"]
    usd_round = defaults["usd_round"]
    lumpsum_round = defaults["lumpsum_round"]
    std_days = defaults["mob_days"]

    if offshore and days_override is not None:
        click.echo("Note: --days is ignored for offshore; standard rate applies.", err=True)

    if batam:
        data = cfg["batam"]
        label = data["name"]
        routing = False
        country_extra = 0
        working_days = std_days if offshore else (days_override if days_override is not None else std_days)
        days = working_days
        fare_raw = data["ferry_one_way"]
        total_fare = _ceil_to(fare_raw * 2 * (1 + buf_pct), 5)
        fare_key = "Ferry (2× one-way)"
        visa = data.get("visa", 0)
        visa_note: str | None = None
    else:
        code = country.upper()  # type: ignore[union-attr]
        countries = cfg.get("countries", {})
        if code not in countries:
            available = ", ".join(sorted(countries.keys()))
            raise click.ClickException(
                f"Country '{code}' not in config. Available: {available}"
            )
        data = countries[code]
        label = data["name"]
        routing = data.get("routing", False)
        if offshore:
            working_days = std_days
            routing_extra = 0
            country_extra = 0
        else:
            working_days = days_override if days_override is not None else std_days
            routing_extra = defaults["routing_extra_days"] if routing and days_override is None else 0
            country_extra = data.get("extra_days", 0) if days_override is None else 0
        days = working_days + routing_extra + country_extra
        fare_raw = data["airfare_roundtrip"]
        total_fare = _ceil_to(fare_raw * (1 + buf_pct), 50)
        fare_key = "Airfare (RT)"
        visa = data.get("visa", 0)
        visa_note = data.get("visa_note")

    transport = (data.get("transport_one_way", 0) + sg_transport_ow) * 2
    allowance = allowance_per_day * days
    travel_days = data.get("travel_days_one_way", 1) * 2
    travel_cost = travel_days * travel_day_rate
    extra_total = sum(int(float(amt)) for amt, _ in buffers)
    applied_change_fee = 0 if (batam or fare_raw == 0) else change_fee
    hotel_rate = data.get("hotel_per_night", 0)
    hotel = hotel_rate * working_days
    subtotal = total_fare + applied_change_fee + visa + transport + travel_cost + allowance + hotel + extra_total
    lumpsum = _ceil_to(subtotal, lumpsum_round)

    tags = []
    if not offshore and not batam and days_override is None:
        if routing:
            tags.append(f"routing +{defaults['routing_extra_days']}d")
        if country_extra:
            tags.append(f"transit +{country_extra}d")
    tag_str = f"  ({', '.join(tags)})" if tags else ""

    if not offshore and not batam and data.get("onshore_mob_absorbed"):
        click.echo(f"{label.upper()}  ·  Onshore  ·  SGD")
        click.echo()
        click.echo("  Mob/demob not applicable — cost absorbed in engineer day rates.")
        if write_md:
            row = f"| {code} | JEN Engineer | — | — | — |"
            for sid in ("onshore", "offshore"):
                if _read_section_meta(sid) is None:
                    continue
                if _upsert_mob_row(sid, code, "JEN Engineer", row):
                    click.echo(f"  → {_MD_FILE}  [{sid}: {code}]")
        return

    if offshore:
        mode_label = "Offshore (anchorage / sea trial)"
    elif days_override is not None:
        mode_label = "Onshore"
    else:
        mode_label = "Onshore / Offshore"
    header_parts = [label.upper()]
    if mode_label:
        header_parts.append(mode_label)
    header_parts += [f"{days} days{tag_str}", "SGD"]
    click.echo("  ·  ".join(header_parts))

    fare_note = (f"mob + demob tickets, +{defaults['airfare_buffer_pct']}% buffer" if batam
                 else f"flexible return, +{defaults['airfare_buffer_pct']}% buffer")
    pad = "  "

    rows: list[tuple[str, object, str | None]] = [
        (fare_key,          total_fare,          fare_note),
        ("Date Change Fee", applied_change_fee,  "return date change" if applied_change_fee else None),
        ("Work Visa",       visa,                f"⚠  {visa_note}" if visa_note else None),
        ("Transport",       transport,           "SG + destination, arrival + departure"),
        ("Travel Time",     travel_cost,         f"500/day × {travel_days} days" if travel_cost else None),
        ("Allowance",       allowance,           f"100/day × {days} days"),
        ("Hotel",           hotel,               f"{hotel_rate}/night × {working_days} nights"),
    ]
    for amt, lbl in buffers:
        rows.append((lbl, int(float(amt)), "manual"))

    display_rows = [(k, v, n) for k, v, n in rows if v]
    w = max((len(k) for k, *_ in display_rows), default=14)
    w = max(w, len("Lumpsum (SGD)"), len("Base Unit Cost"))

    click.echo()
    _print_rate_rows(display_rows, indent=4)
    click.echo()

    sep = "─" * (w + 12)
    click.echo(f"    {sep}")
    click.echo(f"    {'Subtotal':<{w}}  {_fmt_rate(subtotal):>8}")
    click.echo(f"    {'Lumpsum (SGD)':<{w}}  {_fmt_rate(lumpsum):>8}")

    buc     = _ceil_to(lumpsum / (1 - buc_gm), lumpsum_round)
    sp_sgd  = _ceil_to(buc / (1 - selling_gm), lumpsum_round)
    mob_sgd = _round_to(sp_sgd / 2, lumpsum_round)
    mob_usd = _ceil_to(mob_sgd / usd_rate, usd_round)

    click.echo()
    click.echo(f"    COST")
    click.echo(f"    {'Base Unit Cost':<{w}}  {_fmt_rate(buc):>8}  SGD  (+{int(buc_gm*100)}% GM)")
    click.echo()
    click.echo(f"    SELLING PRICE  (+{int(selling_gm*100)}% GM on BUC)")
    click.echo(f"    {'':>{w}}  {'SGD':>8}   {'USD':>8}")
    click.echo(f"    {'Mob':<{w}}  {_fmt_rate(mob_sgd):>8}   {_fmt_rate(mob_usd):>8}")
    click.echo(f"    {'Demob':<{w}}  {_fmt_rate(mob_sgd):>8}   {_fmt_rate(mob_usd):>8}")
    click.echo(f"    {'Mob/Demob':<{w}}  {_fmt_rate(mob_sgd * 2):>8}   {_fmt_rate(mob_usd * 2):>8}")

    if write_md:
        row_loc = "Batam" if batam else code
        for sid in ("onshore", "offshore"):
            meta = _read_section_meta(sid)
            if meta is None:
                continue
            cur     = mob_md_currency.upper() if mob_md_currency else meta["currency"]
            mob_val = mob_usd if cur == "USD" else mob_sgd
            row = (f"| {row_loc} | JEN Engineer |"
                   f" {_fmt_rate(mob_val)} | {_fmt_rate(mob_val)} |"
                   f" {_fmt_rate(mob_val * 2)} |")
            if _upsert_mob_row(sid, row_loc, "JEN Engineer", row):
                click.echo(f"  → {_MD_FILE}  [{sid}: {row_loc}]")
            else:
                click.echo(f"  ↓ {_MD_FILE}  [{sid}] not found — run bid rate --{sid} --md first", err=True)


@click.command("mob-config")
@click.argument("output", default="mob_config.xlsx", required=False, metavar="OUTPUT")
def mob_config_cmd(output: str) -> None:
    """Export mob/demob config to Excel for review and sharing.

    \b
    Examples:
      bid mob-config
      bid mob-config ~/Desktop/mob_config.xlsx
    """
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    cfg = _load_mob_config()
    defaults = cfg["defaults"]
    wb = openpyxl.Workbook()

    HDR_FONT  = Font(bold=True, color="FFFFFF", size=11)
    HDR_FILL  = PatternFill("solid", fgColor="1F4E79")
    SUBHDR_FILL = PatternFill("solid", fgColor="BDD7EE")
    SUBHDR_FONT = Font(bold=True, size=11)
    CENTER    = Alignment(horizontal="center", vertical="center", wrap_text=True)
    WRAP      = Alignment(wrap_text=True, vertical="top")

    def _style_header(ws, row=1):
        for cell in ws[row]:
            cell.font = HDR_FONT
            cell.fill = HDR_FILL
            cell.alignment = CENTER

    def _autowidth(ws, extra=4, cap=45):
        for col in ws.columns:
            max_len = max((len(str(cell.value or "")) for cell in col), default=8)
            ws.column_dimensions[get_column_letter(col[0].column)].width = min(max_len + extra, cap)

    # ── Sheet 1: Countries ────────────────────────────────────────────────────
    ws = wb.active
    ws.title = "Countries"
    ws.row_dimensions[1].height = 30

    headers = [
        "Code", "Name",
        "Airfare RT\n(SGD)", "Visa\n(SGD)", "Visa Note",
        "Transport\nOne-Way (SGD)", "Hotel/Night\n(SGD)", "Travel Days\n(One-Way)",
        "Routing\n(+2 days)", "Extra Days\n(transit)",
        "Comments",
    ]
    ws.append(headers)
    _style_header(ws)

    countries = cfg.get("countries", {})
    for code, data in sorted(countries.items()):
        row = [
            code,
            data.get("name", ""),
            data.get("airfare_roundtrip", 0),
            data.get("visa", 0),
            data.get("visa_note", ""),
            data.get("transport_one_way", 0),
            data.get("hotel_per_night", 0),
            data.get("travel_days_one_way", 0),
            "Yes" if data.get("routing") else "",
            data.get("extra_days", "") or "",
            "",
        ]
        ws.append(row)
        for cell in ws[ws.max_row]:
            cell.alignment = WRAP

    # Number format for SGD columns
    for col_idx in [3, 4, 6, 7]:
        for row in ws.iter_rows(min_row=2, min_col=col_idx, max_col=col_idx):
            for cell in row:
                cell.number_format = '#,##0'

    _autowidth(ws)
    ws.column_dimensions["E"].width = 35   # Visa Note
    ws.column_dimensions["K"].width = 30   # Comments
    ws.freeze_panes = "A2"

    # ── Sheet 2: Batam ────────────────────────────────────────────────────────
    ws2 = wb.create_sheet("Batam")
    ws2.row_dimensions[1].height = 25
    ws2.append(["Field", "Value (SGD)", "Notes", "Comments"])
    _style_header(ws2)

    batam = cfg.get("batam", {})
    batam_notes = {
        "name":              "Display name",
        "ferry_one_way":     "One-way ferry ticket estimate (×2 for mob + demob, +20% buffer applied)",
        "visa":              "Visa cost",
        "transport_one_way": "Land transport one way (destination side)",
        "hotel_per_night":   "Hotel per night",
        "travel_days_one_way": "0 — 45-min ferry, not a full travel day",
    }
    for key, val in batam.items():
        ws2.append([key, val, batam_notes.get(key, ""), ""])
    _autowidth(ws2)
    ws2.column_dimensions["C"].width = 50
    ws2.column_dimensions["D"].width = 30

    # ── Sheet 3: Defaults ─────────────────────────────────────────────────────
    ws3 = wb.create_sheet("Defaults")
    ws3.row_dimensions[1].height = 25
    ws3.append(["Setting", "Value", "Description", "Comments"])
    _style_header(ws3)

    default_desc = {
        "mob_days":               "Standard working-day mob/demob period",
        "airfare_buffer_pct":     "% buffer applied to airfare for price volatility",
        "airfare_change_fee":     "Return date change fee (SGD); assumed to occur once",
        "allowance_per_day":      "Daily engineer abroad allowance (SGD)",
        "engineer_travel_day_rate": "Engineer time cost per calendar travel day, capped at 8 hrs (SGD)",
        "sg_transport_one_way":   "Taxi to/from Changi Airport (SGD), same for all destinations",
        "lumpsum_round":          "Round final lumpsum to nearest N (SGD)",
        "routing_extra_days":     "Extra days added for routing-heavy destinations (BR, GY, NA, SN)",
        "buc_gm_pct":             "% GM applied to lumpsum to get Base Unit Cost",
        "selling_gm_pct":         "% GM applied to BUC to get selling price",
        "usd_exchange_rate":      "SGD per 1 USD exchange rate assumption",
        "usd_round":              "USD rounding granularity (finer than SGD to stay near exchange rate)",
    }
    for key, val in defaults.items():
        ws3.append([key, val, default_desc.get(key, ""), ""])
    _autowidth(ws3)
    ws3.column_dimensions["C"].width = 55
    ws3.column_dimensions["D"].width = 30

    # Shade alternate rows on all sheets for readability
    ALT_FILL = PatternFill("solid", fgColor="F2F7FC")
    for sheet in [ws, ws2, ws3]:
        for i, row in enumerate(sheet.iter_rows(min_row=2), start=2):
            if i % 2 == 0:
                for cell in row:
                    if not cell.fill or cell.fill.fgColor.rgb in ("00000000", "FFFFFFFF"):
                        cell.fill = ALT_FILL

    wb.save(output)
    click.echo(f"Exported → {output}")


# ── End mob/demob helpers ─────────────────────────────────────────────────────


# ── Schedule ──────────────────────────────────────────────────────────────────

@click.command("schedule")
@click.argument("input_file", type=click.Path(exists=True, path_type=Path))
@click.option("--start", "start_date_str", default=None, metavar="YYYY-MM-DD",
              help="Project start date (overrides 'start:' in markdown)")
@click.option("--open", "open_after", is_flag=True,
              help="Open the output file after generation")
def schedule_cmd(input_file: Path, start_date_str: str | None, open_after: bool) -> None:
    """Generate an Excel Gantt chart from a markdown schedule file.

    \b
    Markdown format:
      # Project Name
      start: 2026-08-01

      ## Phase Name
      - Item description: 12–14 wks EXW NO
      - Another item: 4 wks
      - milestone: Key Milestone

      ## Next Phase [after: Phase Name]
      - Item: 3 wks

    \b
    Parallel phases: give both the same [after:] dependency.
    Multi-dep join:  [after: Phase A, Phase B]

    \b
    Examples:
      bid schedule schedule.md
      bid schedule schedule.md --start 2026-09-01 --open
    """
    from util.schedule import parse_schedule, generate_excel

    md_text = input_file.read_text(encoding="utf-8")
    schedule = parse_schedule(md_text)

    if start_date_str:
        from datetime import date
        schedule.start_date = date.fromisoformat(start_date_str)

    output_path = input_file.with_suffix(".xlsx")
    generate_excel(schedule, output_path)
    click.echo(f"Generated → {output_path}")

    if open_after:
        open_with_default_app(output_path)


# ── End schedule ──────────────────────────────────────────────────────────────


@click.command("bond")
@click.argument("price", required=False, default=None, type=float)
@click.option(
    "-p", "--percent", "bond_percent", type=float, default=10.0, show_default=True,
    help="Performance bond percentage of project price",
)
@click.option(
    "-d", "--duration", "project_months", type=float, default=None, metavar="MONTHS",
    help="Project execution duration in months (contract start to completion)",
)
@click.option(
    "-w", "--warranty", "warranty_months", type=float, default=None, metavar="MONTHS",
    help="Warranty period in months",
)
@click.option(
    "-r", "--rate", "premium_rate", type=float, default=1.0, show_default=True,
    help="Bond issuance premium rate, %% per annum",
)
def bond(
    price: float | None,
    bond_percent: float,
    project_months: float | None,
    warranty_months: float | None,
    premium_rate: float,
) -> None:
    """
    Compute performance bond amount and its issuance cost.

    \b
    Bond amount = project price x bond percentage (default 10%, the
    typical rate requested in tenders).
    Bond is held from contract start until 30 days after the Warranty
    Period expires, so its total duration = project duration + warranty
    period + 30 days. Issuance cost (the premium charged by the bank/
    insurer to issue the bond) = bond amount x premium rate p.a. x
    (total duration / 12), to be costed into the project.

    \b
    Examples:
      bid bond 500000
      bid bond 500000 -d 6 -w 12
      bid bond 500000 -p 5 -d 6 -w 18 -r 1.5
    """
    if price is None:
        price = click.prompt("Enter project price", type=float)
    if project_months is None:
        project_months = click.prompt(
            "Enter project execution duration in months", type=float, default=0.0
        )
    if warranty_months is None:
        warranty_months = click.prompt(
            "Enter warranty period in months", type=float, default=12.0
        )

    bond_amount = price * bond_percent / 100
    # 30-day grace period after warranty expiry, approximated as 1 month
    total_months = project_months + warranty_months + 1
    premium = bond_amount * premium_rate / 100 * (total_months / 12)

    click.echo(f"Project price:      {price:,.2f}")
    click.echo(f"Bond percentage:    {bond_percent:g}%")
    click.echo(f"Performance bond:   {bond_amount:,.2f}")
    click.echo(
        f"Bond validity:      {project_months:g}mo project "
        f"+ {warranty_months:g}mo warranty + 30 days "
        f"(~{total_months:g} months total)"
    )
    click.echo(f"Premium rate:       {premium_rate:g}% p.a.")
    click.echo(f"Bond issuance cost: {premium:,.2f}")


# ── End bond ──────────────────────────────────────────────────────────────────


# ── Warranty extension ──────────────────────────────────────────────────────

# Worst-case anchor for the included base warranty (18 months from delivery,
# vs. 12 months from commissioning — 18mo is the longer/worst case if
# commissioning drags). Used only to translate extension months into an
# actual "years from delivery" figure for readers unfamiliar with the tier
# scheme; it does not affect the tier/rate calculation itself.
WARRANTY_BASE_MONTHS = 18

# (year label, start month exclusive, end month exclusive or None, annual rate)
# Extension clock starts at 0 the moment the included base warranty (18mo
# delivery / 12mo commissioning, whichever earlier) ends — manufacturer
# coverage is assumed already expired by then, so every month here is fully
# self-insured. Rates apply to material cost only; site visits during the
# extension are billed separately as T&M, not priced into this rate.
WARRANTY_TIERS = [
    ("Y2", 0, 12, 0.015),
    ("Y3", 12, 24, 0.02),
    ("Y4", 24, 36, 0.025),
    ("Y5+", 36, None, 0.03),
]

# GM% applied margin-on-selling-price (price = cost / (1 - gm)), matching the
# convention already used by `bid mob` (buc_gm_pct / selling_gm_pct in
# mob_config.toml). Two stages: cost -> Base Unit Cost -> Selling Price.
WARRANTY_BUC_GM_PCT = 5.0
WARRANTY_SELL_GM_PCT = 20.0


def _warranty_cumulative_cost(price: float, months: float) -> float:
    "Extended warranty cost for `months` beyond the end of the base included warranty."
    cost = 0.0
    for _, start, end, rate in WARRANTY_TIERS:
        if months <= start:
            break
        span = (months if end is None else min(months, end)) - start
        cost += price * rate / 12 * span
    return cost


def _warranty_tier_at(months: float) -> tuple[str, float]:
    "Tier label and annual rate applicable at the given month of the extension."
    for label, start, end, rate in WARRANTY_TIERS:
        if end is None or months <= end:
            return label, rate
    return WARRANTY_TIERS[-1][0], WARRANTY_TIERS[-1][3]


def _warranty_price_at(
    price: float, months: float, buc_gm_pct: float, sell_gm_pct: float
) -> dict:
    "Cost / BUC / GM$ / Sell at cumulative `months` of extension."
    cost = _warranty_cumulative_cost(price, months)
    buc = cost / (1 - buc_gm_pct / 100)
    sell = _round_to(buc / (1 - sell_gm_pct / 100), 1)
    return {"cost": cost, "buc": buc, "gm_dollar": sell - buc, "sell": sell}


def _warranty_table_rows(
    price: float, checkpoints: list, buc_gm_pct: float, sell_gm_pct: float
) -> list:
    "Cumulative warranty rows (dicts) for the given month checkpoints."
    rows = []
    prev = {"cost": 0.0, "buc": 0.0, "gm_dollar": 0.0, "sell": 0.0}
    for m in checkpoints:
        label, rate = _warranty_tier_at(m)
        cur = _warranty_price_at(price, m, buc_gm_pct, sell_gm_pct)
        rows.append(
            {
                "months": m,
                "duration": f"{m / 12:g} yr",
                "years_from_delivery": (WARRANTY_BASE_MONTHS + m) / 12,
                "year": label,
                "rate": rate,
                "cost": cur["cost"],
                "cost_delta": cur["cost"] - prev["cost"],
                "buc": cur["buc"],
                "gm_dollar": cur["gm_dollar"],
                "sell": cur["sell"],
                "sell_delta": cur["sell"] - prev["sell"],
            }
        )
        prev = cur
    return rows


def _warranty_incremental_line(
    price: float,
    from_months: int,
    to_months: "int | None",
    max_months: int,
    buc_gm_pct: float,
    sell_gm_pct: float,
) -> dict:
    "Return target months plus cost/sell increments from `from_months` to the target."
    target = to_months if to_months is not None else max_months
    base = _warranty_price_at(price, from_months, buc_gm_pct, sell_gm_pct)
    tgt = _warranty_price_at(price, target, buc_gm_pct, sell_gm_pct)
    return {
        "target": target,
        "cost_inc": tgt["cost"] - base["cost"],
        "sell_inc": tgt["sell"] - base["sell"],
    }


def _warranty_md_table_lines(rows: list) -> list:
    "Markdown table lines (header + rows) for the given warranty rows."
    lines = [
        "| Ext. Duration | Yr from Delivery | Tier | Rate | Material Cost | Δ Cost | BUC | GM$ | Sell | Δ Sell |",
        "| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for r in rows:
        lines.append(
            f"| {r['duration']} | {r['years_from_delivery']:.1f} | {r['year']} | "
            f"{r['rate'] * 100:.1f}% | {r['cost']:,.2f} | {r['cost_delta']:,.2f} | "
            f"{r['buc']:,.2f} | {r['gm_dollar']:,.2f} | {r['sell']:,.0f} | {r['sell_delta']:,.0f} |"
        )
    return lines


def _warranty_write_md(
    path: "Path",
    price: float,
    rows: list,
    interval_label: str,
    from_months: int,
    to_months,
    max_months: int,
    buc_gm_pct: float,
    sell_gm_pct: float,
) -> None:
    "Write the warranty table as a standalone Markdown file."
    lines = [
        "# Extended Warranty",
        "",
        "Parts & Support only — site visits billed separately as T&M.",
        "",
        f"Material cost (equipment/material only, excl. labour & services): **{price:,.2f}**",
        "",
        f"Material Cost → Base Unit Cost at {buc_gm_pct:g}% GM → Selling Price at "
        f"{sell_gm_pct:g}% GM on BUC.",
        "",
        "Cumulative extension beyond base warranty (18 months from delivery or "
        "12 months from commissioning, whichever occurs earlier). \"Yr from "
        "Delivery\" assumes the worst-case 18-month (delivery-triggered) base "
        "warranty, for readers unfamiliar with the tier scheme:",
        "",
        f"## {interval_label}",
        "",
        *_warranty_md_table_lines(rows),
    ]
    if from_months:
        inc = _warranty_incremental_line(
            price, from_months, to_months, max_months, buc_gm_pct, sell_gm_pct
        )
        lines += [
            "",
            f"**Incremental** — already quoted to {from_months / 12:g} yr, "
            f"extend to {inc['target'] / 12:g} yr: "
            f"Material Cost **{inc['cost_inc']:,.2f}**, Sell **{inc['sell_inc']:,.0f}**",
        ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


_WARRANTY_CSV_HEADER = [
    "Ext. Duration",
    "Months",
    "Yr from Delivery",
    "Tier",
    "Rate (%)",
    "Material Cost",
    "Delta Cost vs Prior",
    "BUC",
    "GM $",
    "Sell",
    "Delta Sell vs Prior",
]


def _warranty_csv_row(r: dict) -> list:
    return [
        r["duration"],
        r["months"],
        f"{r['years_from_delivery']:.1f}",
        r["year"],
        f"{r['rate'] * 100:.1f}",
        f"{r['cost']:.2f}",
        f"{r['cost_delta']:.2f}",
        f"{r['buc']:.2f}",
        f"{r['gm_dollar']:.2f}",
        f"{r['sell']:.0f}",
        f"{r['sell_delta']:.0f}",
    ]


def _warranty_write_csv(path: "Path", rows: list) -> None:
    "Write the warranty table as CSV."
    import csv

    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(_WARRANTY_CSV_HEADER)
        for r in rows:
            writer.writerow(_warranty_csv_row(r))


_WARRANTY_XLSX_HEADER = [
    "Ext. Duration", "Months", "Yr from Delivery", "Tier", "Rate",
    "Material Cost", "Delta Cost vs Prior", "BUC", "GM %", "Profit $", "Sell", "Delta Sell vs Prior",
]


def _warranty_xlsx_append_table(ws, rows: list) -> int:
    "Append a header row + data rows to `ws`; returns the header row index for styling."
    from openpyxl.styles import Alignment, Font, PatternFill

    ws.append(_WARRANTY_XLSX_HEADER)
    header_row = ws.max_row
    for cell in ws[header_row]:
        cell.font = Font(bold=True, color="FFFFFF", size=11)
        cell.fill = PatternFill("solid", fgColor="005BBF")  # Jason Blue
        cell.alignment = Alignment(horizontal="center", vertical="center")

    for r in rows:
        ws.append(
            [
                r["duration"],
                r["months"],
                r["years_from_delivery"],
                r["year"],
                r["rate"],
                r["cost"],
                r["cost_delta"],
                r["buc"],
                r["gm_dollar"] / r["sell"],
                r["gm_dollar"],
                r["sell"],
                r["sell_delta"],
            ]
        )

    for row in ws.iter_rows(min_row=header_row + 1, min_col=3, max_col=3):
        for cell in row:
            cell.number_format = "0.0"
    for row in ws.iter_rows(min_row=header_row + 1, min_col=5, max_col=5):
        for cell in row:
            cell.number_format = "0.0%"
    for row in ws.iter_rows(min_row=header_row + 1, min_col=6, max_col=7):
        for cell in row:
            cell.number_format = "#,##0.00"
    for row in ws.iter_rows(min_row=header_row + 1, min_col=8, max_col=8):
        for cell in row:
            cell.number_format = "#,##0.00"
    for row in ws.iter_rows(min_row=header_row + 1, min_col=9, max_col=9):
        for cell in row:
            cell.number_format = "0.0%"
    for row in ws.iter_rows(min_row=header_row + 1, min_col=10, max_col=10):
        for cell in row:
            cell.number_format = "#,##0.00"
    for row in ws.iter_rows(min_row=header_row + 1, min_col=11, max_col=12):
        for cell in row:
            cell.number_format = "#,##0"

    return header_row


def _warranty_write_xlsx(
    path: "Path",
    price: float,
    rows: list,
    interval_label: str,
    buc_gm_pct: float,
    sell_gm_pct: float,
) -> None:
    "Write the warranty table as a formatted Excel workbook."
    import openpyxl
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Warranty"

    ws.append(["Extended Warranty — Parts & Support only (site visits billed separately, T&M)"])
    ws.append([f"Material cost (equipment/material only, excl. labour & services): {price:,.2f}"])
    ws.append(
        [f"Material Cost → BUC at {buc_gm_pct:g}% GM → Selling Price at {sell_gm_pct:g}% GM on BUC"]
    )
    ws.append([])
    ws.append([interval_label])
    ws["A" + str(ws.max_row)].font = Font(bold=True, size=11)
    header_row = _warranty_xlsx_append_table(ws, rows)

    # Autofit from the header row down only — the title rows above it are
    # long free-text strings confined to column A, and would otherwise blow
    # out column A's width to fit them instead of its actual table content.
    for col_idx in range(1, 13):
        max_len = max(
            (
                len(str(ws.cell(row=r, column=col_idx).value or ""))
                for r in range(header_row, ws.max_row + 1)
            ),
            default=8,
        )
        ws.column_dimensions[get_column_letter(col_idx)].width = min(max_len + 4, 45)

    wb.save(path)


@click.command("warranty")
@click.argument("price", required=False, default=None, type=float)
@click.option(
    "-f", "--from", "from_months", type=int, default=0, show_default=True, metavar="MONTHS",
    help="Extension months already quoted/committed (baseline for the incremental figure)",
)
@click.option(
    "-t", "--to", "to_months", type=int, default=None, metavar="MONTHS",
    help="Target extension months to highlight and/or compute incrementally from --from",
)
@click.option(
    "-m", "--max-months", "max_months", type=int, default=66, show_default=True, metavar="MONTHS",
    help="Table range: max extension months to show (default reaches 7yr from delivery)",
)
@click.option(
    "-6", "--six-month", "six_month", is_flag=True, default=False,
    help="Show the 6-month-interval table instead of the default 1-year-interval table",
)
@click.option(
    "--md", "md_file", is_flag=False, flag_value="warranty.md", default=None,
    type=click.Path(), metavar="[FILE]",
    help="Write output as Markdown (bare --md defaults to warranty.md)",
)
@click.option(
    "-o", "--output", "output_file", type=click.Path(), default=None, metavar="FILE",
    help="Write output as CSV or Excel — format is inferred from the .csv/.xlsx extension",
)
@click.option(
    "-b", "--buc-gm", "buc_gm_pct", type=float, default=WARRANTY_BUC_GM_PCT, show_default=True,
    metavar="PCT", help="GM%% applied to cost to form Base Unit Cost (BUC)",
)
@click.option(
    "-g", "--gm", "sell_gm_pct", type=float, default=WARRANTY_SELL_GM_PCT, show_default=True,
    metavar="PCT", help="GM%% applied to BUC to form the customer Selling Price",
)
def warranty(
    price: float | None,
    from_months: int,
    to_months: int | None,
    max_months: int,
    six_month: bool,
    md_file: str | None,
    output_file: str | None,
    buc_gm_pct: float,
    sell_gm_pct: float,
) -> None:
    """
    Compute extended warranty cost beyond the included base warranty.

    \b
    The included warranty (18 months from delivery or 12 months from
    commissioning, whichever occurs earlier) is free and not calculated
    here — this prices EXTENSIONS beyond that point only. Manufacturer
    coverage is assumed already expired by then, so every extension month
    is fully self-insured risk from month 1.

    \b
    Covers parts replacement + no-manufacturer-backstop risk + admin
    support ONLY. Site visits during the extension are billed separately
    as T&M — not included in this price.

    \b
    Tiered annual rate (of material cost — equipment only, excl. labour
    and services), escalating by extension year:
      Y2 (months 1-12):  1.5% p.a.
      Y3 (months 13-24): 2.0% p.a.
      Y4 (months 25-36): 2.5% p.a.
      Y5+ (month 37+):   3.0% p.a. (flat — does not climb further)

    \b
    That tiered rate is MATERIAL COST, not sell price — it excludes
    labour/services. Material cost is marked up in two stages, matching
    the convention used by `bid mob` (price = cost / (1 - GM%)):
      Material Cost -> Base Unit Cost:  +buc-gm%  (default 5%)
      BUC            -> Selling Price:   +gm%      (default 20%)

    \b
    Examples:
      bid warranty 3119488                  # full cumulative table, 1-year intervals
      bid warranty 3119488 -6               # same, but 6-month intervals
      bid warranty 3119488 -t 42            # highlight the 3.5-year point
      bid warranty 3119488 -f 36 -t 48      # cost to extend from 3yr to 4yr
      bid warranty 3119488 -b 5 -g 25       # override BUC/selling GM%
      bid warranty 3119488 --md             # also write warranty.md
      bid warranty 3119488 -o warranty.xlsx # also write an Excel workbook
      bid warranty 3119488 -o warranty.csv  # also write CSV
    """
    if price is None:
        price = click.prompt(
            "Enter material cost (equipment/material only, excl. labour & services)",
            type=float,
        )

    if six_month:
        checkpoints = set(range(6, max_months + 1, 6))
        interval_label = "6-Month Interval"
    else:
        # First checkpoint at 6mo extension reaches the 2yr-from-delivery mark
        # (18mo base + 6mo), then step by full years (3yr, 4yr, 5yr, ...).
        checkpoints = {m for m in [6, *range(18, max_months + 1, 12)] if m <= max_months}
        interval_label = "1-Year Interval"
    checkpoints = sorted(checkpoints | ({to_months} if to_months else set()))
    rows = _warranty_table_rows(price, checkpoints, buc_gm_pct, sell_gm_pct)

    click.echo("Extended Warranty — Parts & Support only (site visits billed separately, T&M)")
    click.echo(f"Material cost (equipment/material only, excl. labour & services): {price:,.2f}")
    click.echo(
        f"Material Cost → BUC at {buc_gm_pct:g}% GM → Selling Price at {sell_gm_pct:g}% GM on BUC"
    )
    click.echo()
    click.echo(
        "Cumulative extension beyond base warranty "
        "(18mo delivery / 12mo commissioning, whichever earlier). "
        "'Yr from Delivery' assumes the worst-case 18-month (delivery-triggered) "
        "base warranty:"
    )

    click.echo()
    click.echo(f"{interval_label}:")
    click.echo(
        f"  {'Ext.':<8} {'Yr from':<9} {'Tier':<5} {'Rate':>6} "
        f"{'Material':>14} {'Δ Cost':>13} {'BUC':>13} {'GM $':>11} {'Sell':>13} {'Δ Sell':>13}"
    )
    click.echo(
        f"  {'Duration':<8} {'Delivery':<9} {'':<5} {'':>6} "
        f"{'Cost':>14} {'':>13} {'':>13} {'':>11} {'':>13} {'':>13}"
    )
    for r in rows:
        click.echo(
            f"  {r['duration']:<8} {r['years_from_delivery']:<9.1f} {r['year']:<5} "
            f"{r['rate'] * 100:>5.1f}% {r['cost']:>14,.2f} {r['cost_delta']:>13,.2f} "
            f"{r['buc']:>13,.2f} {r['gm_dollar']:>11,.2f} {r['sell']:>13,.0f} "
            f"{r['sell_delta']:>13,.0f}"
        )

    if from_months:
        inc = _warranty_incremental_line(
            price, from_months, to_months, max_months, buc_gm_pct, sell_gm_pct
        )
        click.echo()
        click.echo(
            f"Incremental — already quoted to {from_months / 12:g} yr, "
            f"extend to {inc['target'] / 12:g} yr:"
        )
        click.echo(f"  Material Cost: {inc['cost_inc']:,.2f}   Sell: {inc['sell_inc']:,.0f}")

    if md_file:
        path = Path(md_file)
        _warranty_write_md(
            path, price, rows, interval_label, from_months, to_months, max_months,
            buc_gm_pct, sell_gm_pct,
        )
        click.echo(f"\n→ {path}")

    if output_file:
        path = Path(output_file)
        if path.suffix.lower() == ".csv":
            _warranty_write_csv(path, rows)
        elif path.suffix.lower() == ".xlsx":
            _warranty_write_xlsx(path, price, rows, interval_label, buc_gm_pct, sell_gm_pct)
        else:
            raise click.UsageError(
                f"Unsupported --output extension '{path.suffix}' — use .csv or .xlsx"
            )
        click.echo(f"→ {path}")


# ── End warranty ─────────────────────────────────────────────────────────────


@click.group()
@click.help_option("-h", "--help")
@click.version_option(__version__, "-v", "--version", prog_name="bid")
def bid() -> None:
    "Utilities for bidding."
    pass


# Cast to Group to satisfy type checker (click.group decorator returns Group)
bid_group: click.Group = bid  # type: ignore[assignment]
bid_group.add_command(init)
bid_group.add_command(setup)
bid_group.add_command(clean)
bid_group.add_command(beautify)
bid_group.add_command(haz)
bid_group.add_command(combine_pdf)
# Hidden alias for combine-pdf
cpdf_alias = click.Command(
    name="cpdf",
    callback=combine_pdf.callback,
    params=combine_pdf.params,
    hidden=True,
    help=combine_pdf.help,
)
bid_group.add_command(cpdf_alias)
bid_group.add_command(word2pdf)
bid_group.add_command(audit)
bid_group.add_command(vo)
bid_group.add_command(ho)
bid_group.add_command(co)
bid_group.add_command(rate_cmd)
bid_group.add_command(mob_cmd)
bid_group.add_command(mob_config_cmd)
bid_group.add_command(schedule_cmd)
bid_group.add_command(bond)
bid_group.add_command(warranty)

if __name__ == "__main__":
    bid()
