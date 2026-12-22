#!/usr/bin/env python3
"""Download RefSeq TargetedLoci 16S records and write a FASTA plus BLAST taxid map.

Step 1 of the database build (see README.md). Downloads the bacterial and
archaeal 16S GenBank files from NCBI, checks every record, and writes a new
directory containing:

    16s_ncbi.fasta   one record per RefSeq accession.version
    taxid_map.txt    "<accession.version>\\t<taxid>" in FASTA order
    manifest.json    download URLs, timestamps, checksums and record counts
    source/          the original .gbff.gz downloads

Each record must have an accession.version, a non-empty sequence and exactly
one positive taxid on its source feature. Any failure aborts the run and
nothing is written, and an existing output path is never replaced.
"""

import argparse
from datetime import datetime, timezone
import gzip
import hashlib
from http.client import HTTPException, IncompleteRead
from itertools import zip_longest
import json
import logging
from pathlib import Path
import platform
import re
from tempfile import TemporaryDirectory
from time import sleep
from urllib.error import HTTPError, URLError
from urllib.request import urlopen
import warnings

import Bio
from Bio import BiopythonParserWarning, SeqIO


VERSION = "2.0"
BASE_URL = "https://ftp.ncbi.nlm.nih.gov/refseq/TargetedLoci"
SOURCE_URLS = (
    f"{BASE_URL}/Bacteria/bacteria.16SrRNA.gbff.gz",
    f"{BASE_URL}/Archaea/archaea.16SrRNA.gbff.gz",
)
LOGGER = logging.getLogger(__name__)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-dir", type=Path, required=True,
        help="New directory for prepared files and original downloads (must not exist).",
    )
    return parser.parse_args()


def checksum(path: Path) -> str:
    """Return the SHA-256 checksum of a file."""
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def download(url: str, destination: Path) -> dict[str, str]:
    """Download a file with three attempts and return its provenance."""
    for attempt in range(1, 4):
        try:
            with urlopen(url, timeout=60) as response, destination.open("wb") as handle:
                size = 0
                while chunk := response.read(1024 * 1024):
                    handle.write(chunk)
                    size += len(chunk)
                expected = response.headers.get("Content-Length")
                if expected is not None and size != int(expected):
                    raise IncompleteRead(b"", int(expected) - size)
                modified = response.headers.get("Last-Modified", "")
            return {
                "url": url,
                "file": f"source/{destination.name}",
                "retrieved_at": datetime.now(timezone.utc).isoformat(),
                "last_modified": modified,
                "sha256": checksum(destination),
            }
        except (URLError, TimeoutError, ConnectionError, HTTPException) as error:
            if isinstance(error, HTTPError) and error.code not in (408, 429) and error.code < 500:
                raise
            if attempt == 3:
                raise
            LOGGER.warning("Download attempt %d failed for %s: %s", attempt, url, error)
            sleep(attempt)


def process_records(sources: list[Path], output_dir: Path) -> dict[str, int]:
    """Write FASTA and taxonomy files from GenBank sources; return source counts."""
    seen: set[str] = set()
    counts: dict[str, int] = {}
    with (output_dir / "16s_ncbi.fasta").open("w") as fasta, (output_dir / "taxid_map.txt").open("w") as mapping:
        with warnings.catch_warnings():
            warnings.simplefilter("error", BiopythonParserWarning)
            for source in sources:
                count = 0
                with gzip.open(source, "rt") as handle:
                    for record in SeqIO.parse(handle, "genbank"):
                        if not re.fullmatch(r"\S+\.[0-9]+", record.id):
                            raise ValueError(f"Missing accession.version in {source.name}: {record.id}")
                        if record.id in seen:
                            raise ValueError(f"Duplicate accession: {record.id}")
                        if not record.seq:
                            raise ValueError(f"Empty sequence: {record.id}")
                        taxids = {
                            value.removeprefix("taxon:")
                            for feature in record.features if feature.type == "source"
                            for value in feature.qualifiers.get("db_xref", [])
                            if value.startswith("taxon:")
                        }
                        if len(taxids) != 1:
                            raise ValueError(f"Missing or conflicting taxonomy IDs: {record.id}")
                        taxid = taxids.pop()
                        if not re.fullmatch(r"[0-9]+", taxid) or int(taxid) <= 0:
                            raise ValueError(f"Invalid taxonomy ID for {record.id}: {taxid!r}")
                        SeqIO.write(record, fasta, "fasta")
                        mapping.write(f"{record.id}\t{int(taxid)}\n")
                        seen.add(record.id)
                        count += 1
                if count == 0:
                    raise ValueError(f"Empty GenBank collection: {source.name}")
                counts[source.name] = count
                LOGGER.info("Prepared %d records from %s", count, source.name)
    return counts


def validate_outputs(output_dir: Path, expected_count: int) -> None:
    """Check that FASTA records and taxonomy mappings correspond exactly."""
    seen: set[str] = set()
    with (output_dir / "16s_ncbi.fasta").open() as fasta, (output_dir / "taxid_map.txt").open() as mapping:
        for record, line in zip_longest(SeqIO.parse(fasta, "fasta"), mapping):
            if record is None or line is None:
                raise ValueError("FASTA and taxonomy mapping counts differ")
            fields = line.rstrip("\n").split("\t")
            if len(fields) != 2 or fields[0] != record.id:
                raise ValueError(f"FASTA and taxonomy identifiers differ: {record.id}")
            if not re.fullmatch(r"[0-9]+", fields[1]) or int(fields[1]) <= 0:
                raise ValueError(f"Invalid output taxonomy ID: {record.id}")
            if record.id in seen or not record.seq:
                raise ValueError(f"Duplicate identifier or empty output sequence: {record.id}")
            seen.add(record.id)
    if len(seen) != expected_count or not seen:
        raise ValueError(f"Expected {expected_count} output records; found {len(seen)}")


def prepare_database(output_dir: Path) -> None:
    """Download, validate, and publish a new collection without replacing an existing path."""
    output_dir = output_dir.absolute()
    if output_dir.exists() or output_dir.is_symlink():
        raise FileExistsError(f"Output path already exists: {output_dir}")
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=f".{output_dir.name}-", dir=output_dir.parent) as temporary:
        stage = Path(temporary)
        (stage / "source").mkdir()
        provenance = []
        sources = []
        for url in SOURCE_URLS:
            source = stage / "source" / url.rsplit("/", 1)[-1]
            LOGGER.info("Downloading %s", url)
            provenance.append(download(url, source))
            sources.append(source)
        counts = process_records(sources, stage)
        total = sum(counts.values())
        validate_outputs(stage, total)
        manifest = {
            "created_at": datetime.now(timezone.utc).isoformat(),
            "software": {
                "script": Path(__file__).name,
                "version": VERSION,
                "script_sha256": checksum(Path(__file__)),
                "python": platform.python_version(),
                "biopython": Bio.__version__,
            },
            "sources": [{**item, "records": counts[Path(item["file"]).name]} for item in provenance],
            "total_records": total,
            "outputs": {name: {"sha256": checksum(stage / name), "records": total}
                        for name in ("16s_ncbi.fasta", "taxid_map.txt")},
        }
        (stage / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
        if output_dir.exists() or output_dir.is_symlink():
            raise FileExistsError(f"Output path already exists: {output_dir}")
        stage.rename(output_dir)
    LOGGER.info("Published %d records to %s", total, output_dir)


def main() -> int:
    args = parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    try:
        prepare_database(args.output_dir)
    except (OSError, EOFError, ValueError, HTTPException, BiopythonParserWarning) as error:
        LOGGER.error("Preparation failed: %s", error)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
