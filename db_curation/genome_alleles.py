#!/usr/bin/env python3
"""Find candidate 16S additions from complete RefSeq genomes of chosen taxa.

Optional step 2 of the database build (see README.md). For each LABEL=TAXID
given, the script:

1. finds the latest complete-genome RefSeq assemblies under the taxid
   (subtaxa included) with NCBI Entrez,
2. downloads every RefSeq replicon of those assemblies as GenBank
   (cached in OUT/genbank/, so a rerun downloads only what is missing),
3. extracts each annotated 16S rRNA copy and keeps full-length copies
   (1,400-1,700 bp, ACGT only, not partial or pseudo),
4. collapses identical copies into alleles and picks one representative per
   allele, preferring type material, then the lowest assembly accession.

It writes to OUT:

    copies.tsv    every 16S copy found, with its QC result
    alleles.tsv   one row per allele, in the additions.tsv column format

alleles.tsv is a proposal for review, not a final list. The reason column
summarises each allele (copies, strains, and whether a --refseq record already
contains it). An allele found under more than one label gets an empty taxid
and a "SHARED" reason, so build_db.py rejects it until a curator decides.
Copy the rows you accept into db_curation/additions.tsv.
"""

import argparse
from collections import defaultdict
import csv
from dataclasses import dataclass, asdict
import logging
from pathlib import Path
import time

from Bio import Entrez, SeqIO

LOGGER = logging.getLogger(__name__)
MIN_LENGTH, MAX_LENGTH = 1400, 1700
MAX_ASSEMBLIES = 500
ENTREZ_PAUSE = 0.4  # seconds; NCBI allows 3 requests/s without an API key
ALLELE_COLUMNS = ["id", "accession", "start", "end", "strand", "taxid", "organism", "strain",
                  "assembly", "type_material", "reason", "sequence"]


@dataclass
class Copy:
    """One 16S rRNA copy from one replicon; start and end are 1-based inclusive."""
    label: str
    taxid: str
    assembly: str
    type_material: bool
    accession: str
    organism: str
    strain: str
    copy_number: int
    start: int
    end: int
    strand: str
    length: int
    ambiguous: int
    partial_or_pseudo: bool
    qc_pass: bool
    sequence: str


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--taxid", action="append", required=True, metavar="LABEL=TAXID",
                        help="Label and NCBI taxid to search, for example SGSG=53354. Repeatable.")
    parser.add_argument("--out", type=Path, required=True, help="Output directory (created if missing).")
    parser.add_argument("--refseq", type=Path,
                        help="16s_ncbi.fasta from prep_refseq.py; alleles already contained in a record are noted.")
    parser.add_argument("--email", help="Contact email sent to NCBI Entrez (recommended by NCBI).")
    args = parser.parse_args()
    try:
        args.taxa = {label: taxid for label, taxid in (item.split("=", 1) for item in args.taxid)}
    except ValueError:
        parser.error("--taxid must be LABEL=TAXID")
    if not all(taxid.isdigit() for taxid in args.taxa.values()):
        parser.error("--taxid values must be numeric NCBI taxids")
    return args


def entrez(function, **kwargs):
    """Call an Entrez function, parse its XML reply, and pause to respect NCBI rate limits."""
    time.sleep(ENTREZ_PAUSE)
    with function(**kwargs) as handle:
        return Entrez.read(handle)


def find_assemblies(taxid: str) -> list[dict]:
    """Return Entrez summaries of the latest complete RefSeq assemblies under a taxid."""
    term = f'txid{taxid}[Organism:exp] AND "complete genome"[filter] AND latest[filter]'
    search = entrez(Entrez.esearch, db="assembly", term=term, retmax=MAX_ASSEMBLIES)
    if int(search["Count"]) > MAX_ASSEMBLIES:
        raise ValueError(f"taxid {taxid} has {search['Count']} complete assemblies; use a narrower taxid")
    if not search["IdList"]:
        return []
    summary = entrez(Entrez.esummary, db="assembly", id=",".join(search["IdList"]))
    return sorted(summary["DocumentSummarySet"]["DocumentSummary"], key=lambda d: d["AssemblyAccession"])


def replicons(assembly: dict) -> list[str]:
    """Return the RefSeq nucleotide accession.versions of an assembly, sorted."""
    links = entrez(Entrez.elink, dbfrom="assembly", db="nuccore", id=assembly.attributes["uid"],
                   linkname="assembly_nuccore_refseq")
    ids = [link["Id"] for linkset in links[0]["LinkSetDb"] for link in linkset["Link"]]
    if not ids:
        return []
    return sorted(summary["AccessionVersion"] for summary in entrez(Entrez.esummary, db="nuccore", id=",".join(ids)))


def fetch_genbank(accession: str, cache: Path) -> Path:
    """Download one nucleotide record as GenBank with features, unless already cached."""
    path = cache / f"{accession}.gbk"
    if not path.exists():
        time.sleep(ENTREZ_PAUSE)
        with Entrez.efetch(db="nuccore", id=accession, rettype="gbwithparts", retmode="text") as handle:
            partial = path.with_suffix(".part")
            partial.write_text(handle.read())
            partial.rename(path)
    return path


def extract_copies(path: Path, label: str, taxid: str, assembly: dict) -> list[Copy]:
    """Return every annotated 16S rRNA copy in a GenBank file, with its QC result."""
    record = SeqIO.read(path, "genbank")
    source = record.features[0].qualifiers if record.features else {}
    infraspecies = assembly["Biosource"]["InfraspeciesList"]
    strain = (source.get("strain") or source.get("isolate")
              or [infraspecies[0]["Sub_value"] if infraspecies else ""])[0]
    features = [f for f in record.features
                if f.type == "rRNA" and "16S" in f.qualifiers.get("product", [""])[0]]
    copies = []
    for number, feature in enumerate(features, 1):
        sequence = str(feature.extract(record.seq)).upper()
        ambiguous = sum(base not in "ACGT" for base in sequence)
        location = str(feature.location)
        partial = "<" in location or ">" in location or "pseudo" in feature.qualifiers
        copies.append(Copy(
            label=label, taxid=taxid, assembly=assembly["AssemblyAccession"],
            type_material=bool(assembly.get("FromType", "")), accession=record.id,
            organism=record.annotations.get("organism", ""), strain=strain, copy_number=number,
            start=int(feature.location.start) + 1, end=int(feature.location.end),
            strand="+" if feature.location.strand == 1 else "-", length=len(sequence), ambiguous=ambiguous,
            partial_or_pseudo=partial,
            qc_pass=MIN_LENGTH <= len(sequence) <= MAX_LENGTH and ambiguous == 0 and not partial,
            sequence=sequence,
        ))
    return copies


def collapse_alleles(copies: list[Copy], refseq: dict[str, str]) -> list[dict[str, str]]:
    """Group QC-passing copies by sequence; return one additions-format row per allele.

    Alleles are ordered by label, then by copy count (most first), then by
    representative ID. refseq maps RefSeq IDs to sequences, for the
    already-contained note; pass {} to skip it.
    """
    groups: dict[str, list[Copy]] = defaultdict(list)
    for copy in copies:
        if copy.qc_pass:
            groups[copy.sequence].append(copy)
    rows = []
    for sequence, members in groups.items():
        rep = min(members, key=lambda c: (not c.type_material, c.assembly, c.accession, c.copy_number))
        labels = sorted({c.label for c in members})
        reason = f"{len(members)} copies in {len({c.assembly for c in members})} assemblies"
        if len(labels) > 1:
            reason = f"SHARED by {'+'.join(labels)}: decide the taxid before adding; {reason}"
        contained = sorted(rid for rid, rseq in refseq.items() if sequence in rseq or rseq in sequence)
        if contained:
            reason += f"; contained in {', '.join(contained)}"
        rows.append({
            "id": f"{rep.accession}_{rep.start}-{rep.end}", "accession": rep.accession,
            "start": str(rep.start), "end": str(rep.end), "strand": rep.strand,
            "taxid": rep.taxid if len(labels) == 1 else "", "organism": rep.organism, "strain": rep.strain,
            "assembly": rep.assembly, "type_material": "yes" if rep.type_material else "no",
            "reason": f"{rep.label}: {reason}", "sequence": sequence, "_sort": (rep.label, -len(members)),
        })
    rows.sort(key=lambda row: (row.pop("_sort"), row["id"]))
    return rows


def write_tsv(path: Path, rows: list[dict], columns: list[str]) -> None:
    with path.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, columns, delimiter="\t", lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def main() -> int:
    args = parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    Entrez.tool = "16s-nf-db-curation"
    Entrez.email = args.email
    cache = args.out / "genbank"
    cache.mkdir(parents=True, exist_ok=True)

    copies: list[Copy] = []
    for label, taxid in args.taxa.items():
        assemblies = find_assemblies(taxid)
        LOGGER.info("%s (taxid %s): %d complete assemblies", label, taxid, len(assemblies))
        for assembly in assemblies:
            found = [c for accession in replicons(assembly)
                     for c in extract_copies(fetch_genbank(accession, cache), label, taxid, assembly)]
            LOGGER.info("  %s: %d 16S copies, %d pass QC", assembly["AssemblyAccession"],
                        len(found), sum(c.qc_pass for c in found))
            copies.extend(found)

    refseq = {r.id: str(r.seq).upper() for r in SeqIO.parse(args.refseq, "fasta")} if args.refseq else {}
    alleles = collapse_alleles(copies, refseq)
    copy_rows = [{k: v for k, v in asdict(c).items() if k != "sequence"} for c in copies]
    write_tsv(args.out / "copies.tsv", copy_rows, [k for k in Copy.__dataclass_fields__ if k != "sequence"])
    write_tsv(args.out / "alleles.tsv", alleles, ALLELE_COLUMNS)
    LOGGER.info("%d copies, %d pass QC, %d alleles written to %s",
                len(copies), sum(c.qc_pass for c in copies), len(alleles), args.out / "alleles.tsv")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
