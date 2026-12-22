#!/usr/bin/env python3
"""Build a versioned 16s-ncbi BLAST database from prep_refseq.py output plus curated additions.

Step 3 of the database build (see README.md). Writes a new directory, normally
named YYYY-MM-DD_<version>_16s-ncbi, in the layout 16s-nf reads:

    16s-ncbi           FASTA: RefSeq records, then additions in additions.tsv order
    16s-ncbi.n*        BLAST v5 nucleotide database (makeblastdb -parse_seqids)
    taxid_map.txt      "<id>\\t<taxid>" for every FASTA record, in FASTA order
    built_taxids.txt   "<id> <taxid>" read back from the BLAST database
    metadata.json      dbname, version and counts, read by the pipeline's add_db_metadata.py
    manifest.json      RefSeq provenance, additions, build software and output checksums

The build fails, leaving nothing behind, if an additions row is malformed or
repeated, or if the taxids read back from the BLAST database differ from
taxid_map.txt. An existing output path is never replaced.
"""

import argparse
import csv
from datetime import datetime, timezone
import hashlib
import json
import logging
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory

LOGGER = logging.getLogger(__name__)
DBNAME = "16s-ncbi"
SOURCE = "https://www.ncbi.nlm.nih.gov/refseq/targetedloci/16S_process/"
ADDITION_COLUMNS = ["id", "accession", "start", "end", "strand", "taxid", "organism", "strain",
                    "assembly", "type_material", "reason", "sequence"]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--refseq", type=Path, required=True, help="prep_refseq.py output directory.")
    parser.add_argument("--additions", type=Path, help="Curated additions TSV (db_curation/additions.tsv).")
    parser.add_argument("--version", required=True, help="Database version, for example 1.2.")
    parser.add_argument("--date", required=True, help="Release date, YYYY-MM-DD.")
    parser.add_argument("--out", type=Path, required=True, help="New output directory (must not exist).")
    args = parser.parse_args()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", args.date):
        parser.error("--date must be YYYY-MM-DD")
    return args


def checksum(path: Path) -> str:
    """Return the SHA-256 checksum of a file."""
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def read_additions(path: Path) -> list[dict[str, str]]:
    """Read and check the curated additions TSV; return its rows in file order."""
    with path.open(newline="") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        if reader.fieldnames != ADDITION_COLUMNS:
            raise ValueError(f"{path.name} columns must be: {' '.join(ADDITION_COLUMNS)}")
        rows = list(reader)
    for row in rows:
        start, end, sequence = int(row["start"]), int(row["end"]), row["sequence"]
        if row["id"] != f"{row['accession']}_{start}-{end}":
            raise ValueError(f"ID must be <accession>_<start>-<end>: {row['id']}")
        if not re.fullmatch(r"[1-9][0-9]*", row["taxid"]):
            raise ValueError(f"Invalid taxid for {row['id']}: {row['taxid']!r}")
        if row["strand"] not in ("+", "-"):
            raise ValueError(f"Strand must be + or -: {row['id']}")
        if len(sequence) != end - start + 1 or not re.fullmatch("[ACGT]+", sequence):
            raise ValueError(f"Sequence must be {end - start + 1} bp of ACGT only: {row['id']}")
    return rows


def fasta_header(row: dict[str, str]) -> str:
    """Return the FASTA header for an addition, written in the style of RefSeq 16S titles."""
    return (f">{row['id']} {row['organism']} strain {row['strain']} 16S ribosomal RNA "
            f"({row['assembly']} genome copy {row['accession']} {row['start']}..{row['end']} "
            f"strand {row['strand']})")


def run(*command: str, cwd: Path) -> str:
    """Run a command in cwd and return its stdout; raise on failure."""
    return subprocess.run(command, cwd=cwd, check=True, capture_output=True, text=True).stdout


def build(refseq: Path, additions: list[dict[str, str]], stage: Path) -> int:
    """Write the FASTA, taxid map and BLAST database into stage; return the record count."""
    refseq_ids = [line.split("\t", 1)[0] for line in (refseq / "taxid_map.txt").open()]
    added_ids = [row["id"] for row in additions]
    if len(set(added_ids)) != len(added_ids):
        raise ValueError("Addition IDs repeat")

    fasta = stage / DBNAME
    shutil.copyfile(refseq / "16s_ncbi.fasta", fasta)
    with fasta.open("a") as handle:
        for row in additions:
            handle.write(fasta_header(row) + "\n")
            handle.writelines(row["sequence"][i:i + 60] + "\n" for i in range(0, len(row["sequence"]), 60))
    taxid_map = stage / "taxid_map.txt"
    shutil.copyfile(refseq / "taxid_map.txt", taxid_map)
    with taxid_map.open("a") as handle:
        handle.writelines(f"{row['id']}\t{row['taxid']}\n" for row in additions)

    LOGGER.info("Running makeblastdb on %d records", len(refseq_ids) + len(additions))
    run("makeblastdb", "-in", DBNAME, "-dbtype", "nucl", "-parse_seqids", "-taxid_map", "taxid_map.txt",
        "-title", DBNAME, "-out", DBNAME, cwd=stage)
    built = run("blastdbcmd", "-db", DBNAME, "-entry", "all", "-outfmt", "%a %T", cwd=stage)
    (stage / "built_taxids.txt").write_text(built)
    # makeblastdb silently gives taxid 0 to IDs it cannot parse (for example "acc:1-10").
    if built.split() != taxid_map.read_text().split():
        raise ValueError("Taxids in the BLAST database differ from taxid_map.txt")
    return len(refseq_ids) + len(additions)


def write_metadata(stage: Path, refseq: Path, additions_path: Path | None,
                   additions: list[dict[str, str]], version: str, date: str, total: int) -> None:
    """Write manifest.json and metadata.json for a built database."""
    fasta = stage / DBNAME
    manifest = json.loads((refseq / "manifest.json").read_text())
    manifest["created_at"] = datetime.now(timezone.utc).isoformat()
    manifest["build"] = {
        "script": Path(__file__).name,
        "script_sha256": checksum(Path(__file__)),
        "makeblastdb": run("makeblastdb", "-version", cwd=stage).splitlines()[0],
        "version": version,
        "date": date,
    }
    manifest["total_records"] = total
    if additions_path:
        manifest["additions"] = {
            "file": additions_path.name,
            "sha256": checksum(additions_path),
            "records": [{**{k: v for k, v in row.items() if k != "sequence"},
                         "length": len(row["sequence"]),
                         "sha256": hashlib.sha256(row["sequence"].encode()).hexdigest()}
                        for row in additions],
        }
    manifest["outputs"] = {name: {"sha256": checksum(stage / name), "records": total}
                           for name in (DBNAME, "taxid_map.txt")}
    (stage / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")

    with fasta.open() as handle:
        # number-of-letters counts sequence-line bytes including newlines, as in every release so far.
        letters = sum(len(line) for line in handle if not line.startswith(">"))
    metadata = {
        "dbname": DBNAME,
        "version": version,
        "date": date,
        "number-of-sequences": total,
        "dbtype": "Nucleotide",
        "number-of-letters": letters,
        "source": SOURCE,
        "last-updated": f"{date}T00:00:00",
        "bytes-total": fasta.stat().st_size,
    }
    (stage / "metadata.json").write_text(json.dumps(metadata, indent=2) + "\n")


def build_database(refseq: Path, additions_path: Path | None, version: str, date: str, out: Path) -> None:
    """Build in a hidden staging directory next to out, then rename it into place."""
    out = out.absolute()
    if out.exists() or out.is_symlink():
        raise FileExistsError(f"Output path already exists: {out}")
    additions = read_additions(additions_path) if additions_path else []
    out.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=f".{out.name}-", dir=out.parent) as temporary:
        stage = Path(temporary)
        total = build(refseq, additions, stage)
        write_metadata(stage, refseq, additions_path, additions, version, date, total)
        stage.chmod(0o755)
        if out.exists() or out.is_symlink():
            raise FileExistsError(f"Output path already exists: {out}")
        stage.rename(out)
    LOGGER.info("Built %s: %d records (%d added)", out, total, len(additions))


def main() -> int:
    args = parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    try:
        build_database(args.refseq, args.additions, args.version, args.date, args.out)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        LOGGER.error("Build failed: %s", getattr(error, "stderr", None) or error)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
