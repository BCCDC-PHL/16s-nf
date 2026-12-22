# *S. gallolyticus* SGSG and SGSP additions (build 1.2)

The six `additions.tsv` rows for *Streptococcus gallolyticus* subsp.
*gallolyticus* (SGSG, taxid 53354) and subsp. *pasteurianus* (SGSP, taxid
197614) come from this analysis. They first appear in `2026-12-21_1.2_16s-ncbi`.

## Problem

The RefSeq 16S collection (download of 2026-11-09) has no record at taxid 53354:

| Taxid | Name | RefSeq records |
| --- | --- | --- |
| 53354 | *S. gallolyticus* subsp. *gallolyticus* | none |
| 315405 | *S. gallolyticus* (species) | NR_044904.1, ACM 3611 |
| 197614 | *S. pasteurianus* (NCBI's name for SGSP) | NR_043660.1, CIP 107122 |

NR_044904.1 comes from the SGSG type strain (ACM 3611 = DSM 16831). It is a
1997 Sanger sequence (X94337) that is only 97.5% identical to the 16S copies in
the same strain's complete genome: 37 differences, 12 of them Ns. As a result,
most SGSG queries got *S. pasteurianus* as their top hit.

## Evidence

The SGSG and SGSP complete RefSeq genomes were 8 and 16 assemblies, with type
strains for both. They hold 142 16S copies, all full length (1,549 bp) with no
ambiguous bases. Those copies collapse to six alleles, two SGSG and four SGSP,
and no allele is shared between the subspecies. Alleles differ by 1-2 bases
within a subspecies and by 4-5 bases between subspecies (99.68-99.74%
identity). Four positions are fixed differences. The coordinates below are on
the DSM 16831 16S:

| Position | SGSG | SGSP |
| --- | --- | --- |
| 219 | A | T |
| 275 | T | C |
| 1143 | C/G | T |
| 1456 | T | A |

As an independent check, we looked at 126 standalone GenBank 16S records
(1,400-2,000 bp) labelled SGSG or SGSP. 113 of them match their label at all
four sites, and none shows the other subspecies' pattern. Those records are the
queries in `validation/sgsg_sgsp_queries.fasta`.

## Additions

One representative copy per allele, preferring type material:

| `id` | Subspecies | Strain | Type material | Copies / strains with the allele |
| --- | --- | --- | --- | --- |
| `NZ_CP018822.1_16469-18017` | SGSG | DSM 16831 | yes | 41 / 7 |
| `NZ_OZ254910.1_16469-18017` | SGSG | 37 | no | 6 / 1 |
| `NZ_AP042438.1_860188-861736` | SGSP | JCM 12261 | yes | 85 / 15 |
| `NZ_AP042438.1_710645-712193` | SGSP | JCM 12261 | yes | 2 / 2 |
| `NZ_CP116957.1_1637462-1639010` | SGSP | WUSP070 | no | 6 / 1 |
| `NC_015600.1_237191-238739` | SGSP | ATCC 43144 | no | 2 / 1 |

`NZ_CP018822.1_16469-18017` is the addition that fixes the problem. The main
SGSP allele `NZ_AP042438.1_860188-861736` is identical to NR_043660.1, so it
changes no calls. The other four are one-base variants, added so that the
subspecies' known diversity is covered.

The candidates can be regenerated with:

```bash
python db_curation/genome_alleles.py --taxid SGSG=53354 --taxid SGSP=197614 \
    --refseq /path/to/refseq-16s-2026-11-09/16s_ncbi.fasta --email you@example.org --out /path/to/alleles
```

A rerun on 2026-12-22 found 8 SGSG and 24 SGSP complete assemblies and
returned all six alleles with identical sequences. It also found four
single-copy SGSP alleles from SGSP genomes published after November. Those four
are not in `additions.tsv`.

## Result

`evaluate.py` with `validation/sgsg_sgsp_queries.fasta`, counting queries by the
taxid of their top hit:

| Labelled | 1.1 (RefSeq only) | 1.2 (with additions) |
| --- | --- | --- |
| SGSG, 56 queries | 197614: 47, 59310: 8, 315405: 1 | 53354: 51, 59310: 4, 315405: 1 |
| SGSP, 70 queries | 197614: 70 | 197614: 70 |

Taxid 59310 is *S. macedonicus* (NR_037002.1). The SGSG queries whose top hit
is 59310 are noisy partial records. The one 315405 hit is X94337.1, the
submission behind NR_044904.1.

## Caveats

- Position 1456 is near the 3' end. Sanger contigs that stop around 1,420 bp
  lose it, leaving three fixed sites and about 16 bits of margin.
- A query with sequencing errors at two or more of the four sites can flip the
  call. Treat top hits within about 25 bits across the two subspecies as
  unresolved, and confirm with sodA or groEL, or with MALDI.
- Only eight SGSG genomes exist, and three come from one submission, so SGSG
  diversity may be underrepresented.
- NR_044904.1 remains in the database at the species taxid 315405.
- *S. macedonicus* (taxid 59310) was not part of this analysis. Four noisy SGSG
  partials still hit it as top match in 1.2.
