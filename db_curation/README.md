# 16S database curation

These scripts build the `16s-ncbi` BLAST database that 16s-nf searches. Each
build is the current NCBI RefSeq 16S collection (bacteria and archaea) plus a
short, reviewed list of extra sequences in `additions.tsv`. A build is
reproducible from three inputs: a `prep_refseq.py` output directory,
`additions.tsv`, and the version and date you give it.

| File | Step | What it does |
| --- | --- | --- |
| `prep_refseq.py` | 1 | Downloads RefSeq TargetedLoci 16S GenBank files and writes a FASTA and taxid map |
| `genome_alleles.py` | 2 (optional) | Finds 16S alleles in complete RefSeq genomes for chosen taxids, as candidate additions |
| `additions.tsv` | 2 | Curated extra sequences, one row each, with the reason they were added |
| `build_db.py` | 3 | Builds the dated, versioned BLAST database directory the pipeline reads |
| `evaluate.py` | 4 | Compares the top-hit taxids that labelled test queries get from two or more databases |
| `validation/` | 4 | Labelled test queries (`sgsg_sgsp_queries.fasta`) |
| `docs/` | | Write-ups of past curation decisions |
| `tests/` | | Unit tests: `python -m unittest discover -s db_curation/tests` |

## Set up

Use the pipeline environment, which has BLAST+ and Biopython. The scripts need
Python 3.11 or newer.

```bash
conda env create -f environments/environment.yml   # once
conda activate 16s-nf
python -m unittest discover -s db_curation/tests   # run from the repository root
```

All paths below are placeholders. Keep work directories outside the repository,
for example `/path/to/16s/db/work/`.

## 1. Download RefSeq

```bash
python db_curation/prep_refseq.py --output-dir /path/to/16s/db/work/refseq-16s-YYYY-MM-DD
```

The script downloads `bacteria.16SrRNA.gbff.gz` and `archaea.16SrRNA.gbff.gz`
from `https://ftp.ncbi.nlm.nih.gov/refseq/TargetedLoci/` and writes:

- `16s_ncbi.fasta`: one record per RefSeq accession.version
- `taxid_map.txt`: the matching `<accession.version>\t<taxid>` lines
- `manifest.json`: URLs, download times, checksums and record counts
- `source/`: the original downloads

The script checks every record. Each needs an accession.version, a non-empty
sequence and one positive taxid. If any record fails, or a download is
incomplete, the run stops and writes nothing. The output directory must not
already exist.

## 2. Review additions

`additions.tsv` lists sequences that RefSeq lacks but that the database needs.
The usual reason is a taxon whose RefSeq records cannot separate it from a close
relative. Every row stays in every later build until someone removes it, so keep
the list short and give a reason for each row.

| Column | Meaning |
| --- | --- |
| `id` | `<accession>_<start>-<end>`. Use `_`, not `:`: `makeblastdb -parse_seqids` drops the taxid of IDs it cannot parse |
| `accession` | Source nucleotide accession.version |
| `start`, `end`, `strand` | 1-based inclusive coordinates on the source record, and `+` or `-` |
| `taxid` | NCBI taxid that BLAST should report, at the rank you want reported (for example the subspecies) |
| `organism`, `strain`, `assembly`, `type_material` | Where the sequence came from; these go into the FASTA header and manifest |
| `reason` | Why the row exists; keep it to one line |
| `sequence` | The 16S sequence on its own strand, ACGT only, `end - start + 1` bases |

`build_db.py` rejects malformed rows, repeated IDs, non-ACGT bases and
sequences whose length does not match the coordinates.

To look for candidates in complete genomes for a taxon, run
`genome_alleles.py`. It uses NCBI Entrez, and NCBI asks you to identify
yourself with `--email`.

```bash
python db_curation/genome_alleles.py \
    --taxid SGSG=53354 --taxid SGSP=197614 \
    --refseq /path/to/16s/db/work/refseq-16s-YYYY-MM-DD/16s_ncbi.fasta \
    --email you@example.org \
    --out /path/to/16s/db/work/alleles-sgsg-sgsp
```

It writes `copies.tsv`, with every 16S copy found and its QC result, and
`alleles.tsv`, with one row per distinct full-length allele. `alleles.tsv` uses
the `additions.tsv` columns, so you can copy accepted rows across unchanged.
Before you accept a row, check:

- The allele is specific to one label. The script leaves `taxid` empty and
  marks the reason `SHARED` if two labels share an allele.
- The `reason` note says whether a RefSeq record already contains the allele.
  Such an allele adds nothing unless that record has the wrong taxid.
- Edit `reason` to say why the row is in the database.

Commit the `additions.tsv` change with a short note in `docs/` on the evidence.
`docs/sgsg_sgsp_2026.md` is a worked example.

## 3. Build the database

Choose the version and date first. The directory name is
`YYYY-MM-DD_<version>_16s-ncbi`, where the date is the build date. Bump the
minor version for every new build, whether RefSeq was refreshed or
`additions.tsv` changed. Bump the major version only when the source or the
record format changes.

```bash
python db_curation/build_db.py \
    --refseq /path/to/16s/db/work/refseq-16s-YYYY-MM-DD \
    --additions db_curation/additions.tsv \
    --version X.Y --date YYYY-MM-DD \
    --out /path/to/16s/db/work/YYYY-MM-DD_X.Y_16s-ncbi
```

The output directory holds:

- `16s-ncbi`: the FASTA, RefSeq records first, then the additions in file order
- `16s-ncbi.n*`: the BLAST v5 database (`makeblastdb -dbtype nucl -parse_seqids -taxid_map`)
- `taxid_map.txt`: the taxid map given to `makeblastdb`
- `built_taxids.txt`: the `<id> <taxid>` pairs read back with `blastdbcmd`
- `metadata.json`: `dbname`, `version`, `date`, counts and source, read by the pipeline's `add_db_metadata.py`
- `manifest.json`: RefSeq provenance, every addition without its sequence, build software and output checksums

The build stops and writes nothing if the taxids read back from the BLAST
database differ from `taxid_map.txt`. Building the same inputs with the same
version and date gives the same FASTA, taxid map, `metadata.json` and BLAST
files. Only `manifest.json` timestamps differ.

## 4. Evaluate

Compare the new database with the one in use before you deploy it:

```bash
python db_curation/evaluate.py \
    --queries db_curation/validation/sgsg_sgsp_queries.fasta \
    --db /path/to/16s/db/ncbi/latest/16s-ncbi \
    --db /path/to/16s/db/work/YYYY-MM-DD_X.Y_16s-ncbi/16s-ncbi
```

Each query header starts with its expected label and `|`, for example
`>SGSG|PP832592.1`. For each database, the script runs `blastn` with the
pipeline's default thresholds (95% identity, 95% query coverage). It then
counts, per label, the taxid set of each query's highest-bitscore hits. Output
is a TSV on stdout. Results for unchanged taxa should match the old database,
and the taxa an addition targets should improve. Add a labelled query FASTA
under `validation/` for each taxon you curate.

## 5. Deploy

Deploying writes to the shared database directory, so run each command by
hand and check its output before the next one. The paths are placeholders; the
deployed layout is:

```
/path/to/16s/db/
├── databases.csv                    ID,DBNAME,DBVERSION,PATH; read by the pipeline
└── ncbi/
    ├── YYYY-MM-DD_X.Y_16s-ncbi/     one directory per build; never edited after deployment
    └── latest -> YYYY-MM-DD_X.Y_16s-ncbi/
```

```bash
NEW=YYYY-MM-DD_X.Y_16s-ncbi
# 1. Copy. The dry run must list only the new directory and its 15 files.
rsync -rtv --dry-run /path/to/16s/db/work/$NEW/ cluster:/path/to/16s/db/ncbi/$NEW/
rsync -rt /path/to/16s/db/work/$NEW/ cluster:/path/to/16s/db/ncbi/$NEW/

# 2. Check the copy. Checksums must match the local files, and blastdbcmd must read it.
ssh cluster sha256sum /path/to/16s/db/ncbi/$NEW/16s-ncbi /path/to/16s/db/ncbi/$NEW/16s-ncbi.nsq
ssh cluster /path/to/16s-nf-env/bin/blastdbcmd -db /path/to/16s/db/ncbi/$NEW/16s-ncbi -info

# 3. Make it group-readable, as the earlier builds are.
ssh cluster chmod 775 /path/to/16s/db/ncbi/$NEW
ssh cluster "chmod 664 /path/to/16s/db/ncbi/$NEW/*"

# 4. Point latest at it.
ssh cluster ln -sfn $NEW/ /path/to/16s/db/ncbi/latest
```

5. Edit the `ncbi` row of `databases.csv` to the new version and directory,
   for example `ncbi,16s-ncbi,X.Y,/path/to/16s/db/ncbi/YYYY-MM-DD_X.Y_16s-ncbi`.
   The pipeline reads `databases.csv`, not `latest`, so this step makes the new
   build live.

To roll back, point `latest` and `databases.csv` at the previous directory:

```bash
ssh cluster ln -sfn <previous-build>/ /path/to/16s/db/ncbi/latest
```

Leave earlier build directories in place, so past results can be traced to the
exact database that produced them.

## Builds

| Directory | RefSeq download | Additions | Records | Notes |
| --- | --- | --- | --- | --- |
| `2026-11-10_1.1_16s-ncbi` | 2026-11-09 | none | 28,048 | RefSeq only |
| `2026-12-21_1.2_16s-ncbi` | 2026-11-09 | 6 | 28,054 | Adds *S. gallolyticus* SGSG and SGSP alleles; see `docs/sgsg_sgsp_2026.md` |
