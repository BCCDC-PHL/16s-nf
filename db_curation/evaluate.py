#!/usr/bin/env python3
"""Compare which taxids labelled 16S queries hit in one or more BLAST databases.

Step 4 of the database build (see README.md). Each query header starts with
its expected label and a "|", for example ">SGSG|PP832592.1". For every
database, blastn runs with the 16s-nf default thresholds, and the query's
call is the set of taxids among its highest-bitscore hits. The output is a TSV
on stdout with one row per database, label and call:

    database  label  top_taxids  queries

A query with no hit above the thresholds is counted under top_taxids "none".
"""

import argparse
from collections import Counter
import logging
from pathlib import Path
import subprocess

from Bio import SeqIO

LOGGER = logging.getLogger(__name__)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--queries", type=Path, required=True, help="FASTA with LABEL|id headers.")
    parser.add_argument("--db", type=Path, action="append", required=True,
                        help="BLAST database path, for example /path/to/2026-12-21_1.2_16s-ncbi/16s-ncbi. Repeatable.")
    parser.add_argument("--min-identity", type=float, default=95.0, help="blastn -perc_identity (16s-nf minid).")
    parser.add_argument("--min-coverage", type=float, default=95.0, help="blastn -qcov_hsp_perc (16s-nf mincov).")
    parser.add_argument("--threads", type=int, default=4)
    return parser.parse_args()


def top_taxids(blast_tsv: str) -> dict[str, str]:
    """Return query -> comma-joined sorted taxids of its highest-bitscore hits."""
    best: dict[str, tuple[float, set[str]]] = {}
    for line in blast_tsv.splitlines():
        query, bitscore, taxids = line.split("\t")
        score = float(bitscore)
        if query not in best or score > best[query][0]:
            best[query] = (score, set(taxids.split(";")))
        elif score == best[query][0]:
            best[query][1].update(taxids.split(";"))
    return {query: ",".join(sorted(taxa, key=int)) for query, (_, taxa) in best.items()}


def main() -> int:
    args = parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    queries = [record.id for record in SeqIO.parse(args.queries, "fasta")]
    labels = Counter(query.split("|", 1)[0] for query in queries)
    LOGGER.info("%d queries: %s", len(queries), ", ".join(f"{k} {v}" for k, v in sorted(labels.items())))
    print("database\tlabel\ttop_taxids\tqueries")
    for db in args.db:
        LOGGER.info("Searching %s", db)
        result = subprocess.run(
            ["blastn", "-db", str(db), "-query", str(args.queries), "-perc_identity", str(args.min_identity),
             "-qcov_hsp_perc", str(args.min_coverage), "-num_threads", str(args.threads),
             "-outfmt", "6 qseqid bitscore staxids"],
            check=True, capture_output=True, text=True).stdout
        calls = top_taxids(result)
        tally = Counter((query.split("|", 1)[0], calls.get(query, "none")) for query in queries)
        for (label, taxids), count in sorted(tally.items()):
            print(f"{db}\t{label}\t{taxids}\t{count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
