"""Tests for prep_refseq.py, build_db.py and genome_alleles.py.

Run from the repository root in the 16s-nf environment (build tests need
makeblastdb and blastdbcmd on PATH):

    python -m unittest discover -s db_curation/tests -v
"""

import gzip
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from Bio import SeqIO

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build_db  # noqa: E402
import genome_alleles  # noqa: E402
import prep_refseq  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"
HAVE_BLAST = shutil.which("makeblastdb") and shutil.which("blastdbcmd")


def fake_download(sources: dict[str, Path]):
    """Return a download() stand-in that gzips a local GenBank file instead of fetching a URL."""
    def download(url: str, destination: Path) -> dict[str, str]:
        with gzip.open(destination, "wb") as handle:
            handle.write(sources[url.rsplit("/", 1)[-1]].read_bytes())
        return {"url": url, "file": f"source/{destination.name}", "sha256": prep_refseq.checksum(destination)}
    return download


class CurationTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.sources = {"bacteria.16SrRNA.gbff.gz": FIXTURES / "bacteria.gbff",
                        "archaea.16SrRNA.gbff.gz": FIXTURES / "archaea.gbff"}

    def prepare(self, sources=None) -> Path:
        out = self.root / "refseq"
        with patch.object(prep_refseq, "download", fake_download(sources or self.sources)):
            prep_refseq.prepare_database(out)
        return out

    def addition(self, **changes) -> dict[str, str]:
        row = {"id": "NZ_X1.1_11-22", "accession": "NZ_X1.1", "start": "11", "end": "22", "strand": "+",
               "taxid": "53354", "organism": "Test organism", "strain": "T1", "assembly": "GCF_1.1",
               "type_material": "yes", "reason": "test", "sequence": "ACGTACGTACGT"}
        return {**row, **changes}

    def write_additions(self, rows) -> Path:
        path = self.root / "additions.tsv"
        lines = ["\t".join(build_db.ADDITION_COLUMNS)] + ["\t".join(r[c] for c in build_db.ADDITION_COLUMNS) for r in rows]
        path.write_text("\n".join(lines) + "\n")
        return path

    def test_prep_writes_matching_fasta_and_taxid_map(self):
        out = self.prepare()
        originals = [r for name in ("bacteria.gbff", "archaea.gbff") for r in SeqIO.parse(FIXTURES / name, "genbank")]
        records = list(SeqIO.parse(out / "16s_ncbi.fasta", "fasta"))
        mapping = [line.split("\t") for line in (out / "taxid_map.txt").read_text().splitlines()]
        self.assertEqual([r.id for r in records], [r.id for r in originals])
        self.assertEqual([str(r.seq) for r in records], [str(r.seq) for r in originals])
        self.assertEqual([m[0] for m in mapping], [r.id for r in records])
        self.assertEqual(json.loads((out / "manifest.json").read_text())["total_records"], len(originals))

    def test_prep_rejects_bad_taxid_and_writes_nothing(self):
        bad = self.root / "bad.gbff"
        bad.write_text((FIXTURES / "archaea.gbff").read_text().replace("taxon:456", "taxon:abc"))
        with self.assertRaisesRegex(ValueError, "taxonomy ID"):
            self.prepare({**self.sources, "archaea.16SrRNA.gbff.gz": bad})
        self.assertEqual(list(self.root.iterdir()), [bad])

    def test_existing_output_is_never_replaced(self):
        existing = self.root / "refseq"
        existing.mkdir()
        (existing / "keep").write_text("x")
        with self.assertRaises(FileExistsError):
            self.prepare()
        with self.assertRaises(FileExistsError):
            build_db.build_database(self.root, None, "1.0", "2026-01-01", existing)
        self.assertEqual((existing / "keep").read_text(), "x")

    @unittest.skipUnless(HAVE_BLAST, "makeblastdb/blastdbcmd not on PATH")
    def test_build_appends_additions_with_their_taxids(self):
        refseq = self.prepare()
        out = self.root / "2026-01-01_1.1_16s-ncbi"
        build_db.build_database(refseq, self.write_additions([self.addition()]), "1.1", "2026-01-01", out)
        built = dict(line.split() for line in (out / "built_taxids.txt").read_text().splitlines())
        self.assertEqual(built["NZ_X1.1_11-22"], "53354")
        self.assertEqual(len(built), 4)
        metadata = json.loads((out / "metadata.json").read_text())
        self.assertEqual((metadata["version"], metadata["number-of-sequences"]), ("1.1", 4))
        self.assertTrue((out / "16s-ncbi.nsq").exists())

    def test_additions_are_checked(self):
        cases = {
            "ID must be": self.addition(id="NZ_X1.1:11-22"),
            "Invalid taxid": self.addition(taxid="0"),
            "Strand": self.addition(strand="."),
            "Sequence must be 12 bp": self.addition(sequence="ACGTNCGTACGT"),
        }
        for message, row in cases.items():
            with self.subTest(message), self.assertRaisesRegex(ValueError, message):
                build_db.read_additions(self.write_additions([row]))

    @unittest.skipUnless(HAVE_BLAST, "makeblastdb/blastdbcmd not on PATH")
    def test_build_rejects_repeated_addition(self):
        refseq = self.prepare()
        out = self.root / "out"
        additions = self.write_additions([self.addition(), self.addition()])
        with self.assertRaisesRegex(ValueError, "repeat"):
            build_db.build_database(refseq, additions, "1.1", "2026-01-01", out)
        self.assertFalse(out.exists())

    def test_shared_alleles_get_no_taxid_and_type_material_is_preferred(self):
        def copy(label, assembly, sequence, type_material=False):
            return genome_alleles.Copy(
                label=label, taxid={"A": "1", "B": "2"}[label], assembly=assembly, type_material=type_material,
                accession=f"NZ_{assembly}", organism="o", strain="s", copy_number=1, start=1, end=len(sequence),
                strand="+", length=len(sequence), ambiguous=0, partial_or_pseudo=False, qc_pass=True,
                sequence=sequence)
        copies = [copy("A", "GCF_2", "AAAA"), copy("A", "GCF_9", "AAAA", type_material=True),
                  copy("A", "GCF_3", "CCCC"), copy("B", "GCF_4", "CCCC")]
        rows = {r["sequence"]: r for r in genome_alleles.collapse_alleles(copies, {"NR_1.1": "GGAAAAGG"})}
        self.assertEqual(rows["AAAA"]["assembly"], "GCF_9")
        self.assertEqual(rows["AAAA"]["taxid"], "1")
        self.assertIn("contained in NR_1.1", rows["AAAA"]["reason"])
        self.assertEqual(rows["CCCC"]["taxid"], "")
        self.assertIn("SHARED by A+B", rows["CCCC"]["reason"])


if __name__ == "__main__":
    unittest.main()
