# Data provenance

Every external source used for knowledge profiles, analysis or demos gets one row. Rows are added
only after the source has actually been accessed. Copyrighted scores/recordings are never committed;
only derived statistics and our own written summaries with citations.

| ID | Source | Used for | License / terms | Accessed | Stored in repo? |
|---|---|---|---|---|---|
| SRC-IMSLP-META | IMSLP / Petrucci Music Library, https://imslp.org — MediaWiki API (`/api.php`) metadata for composers, works and files | Composer research dataset (§A); collector in `musicascript.datasets.imslp` | Per-file licence as stated on IMSLP (public domain or CC licence); robots.txt allows `/api.php`, disallows file paths; see docs/datasets/IMSLP.md | 2026-12-09 | no — metadata only, kept on external storage |
| SRC-LEACH-2011 | Elizabeth Eva Leach, *Guillaume de Machaut: Secretary, Poet, Musician*. Ithaca and London: Cornell University Press, 2011 | composer.machaut: genres, life, poet-composer oeuvre | copyrighted publication; cited only, no text reproduced; bibliographic record only (catalogue / publisher / reviews); full text not consulted | 2026-12-09 | no |
| SRC-ROBERTSON-2002 | Anne Walters Robertson, *Guillaume de Machaut and Reims: Context and Meaning in His Musical Works*. Cambridge: Cambridge University Press, 2002 | composer.machaut(.motets, .messe): Reims context, chant tenors, David hocket | copyrighted publication; cited only, no text reproduced; bibliographic record only (catalogue / publisher / reviews); full text not consulted | 2026-12-09 | no |
| SRC-EARP-1995 | Lawrence Earp, *Guillaume de Machaut: A Guide to Research*. New York and London: Garland, 1995 | composer.machaut: genres, manuscripts, performance-practice debate | copyrighted publication; cited only, no text reproduced; bibliographic record only (catalogue / publisher / reviews); full text not consulted | 2026-12-09 | no |
| SRC-LEECHWILKINSON-1990 | Daniel Leech-Wilkinson, *Machaut's Mass: An Introduction*. Oxford: Clarendon Press, 1990 | composer.machaut.messe: structure, voices, isorhythm | copyrighted publication; cited only, no text reproduced; bibliographic record only (catalogue / publisher / reviews); full text not consulted | 2026-12-09 | no |
| SRC-BENT-2001 | Margaret Bent, "Isorhythm", in *The New Grove Dictionary of Music and Musicians*, 2nd ed., ed. S. Sadie and J. Tyrrell. London: Macmillan, 2001 (also Grove Music Online) | composer.machaut(.motets, .messe): talea/color, diminution | copyrighted publication; cited only, no text reproduced; bibliographic record only (catalogue / publisher / reviews); full text not consulted | 2026-12-09 | no |
| SRC-FULLER-1992 | Sarah Fuller, "Tendencies and Resolutions: The Directed Progression in *Ars Nova* Music", *Journal of Music Theory* 36/2 (1992): 229–258 | composer.machaut: consonance hierarchy, directed progression, double leading-tone cadence | copyrighted publication; cited only, no text reproduced; bibliographic record only (catalogue / publisher / reviews); full text not consulted | 2026-12-09 | no |
| SRC-HOPPIN-1978 | Richard H. Hoppin, *Medieval Music*. New York: W. W. Norton, 1978 (Norton Introduction to Music History) | composer.machaut: mensuration, modal melody, voice crossing, ars nova traits | copyrighted publication; cited only, no text reproduced; bibliographic record only (catalogue / publisher / reviews); full text not consulted | 2026-12-09 | no |
| SRC-WOLFF-2000 | Christoph Wolff, *Johann Sebastian Bach: The Learned Musician*. New York: W. W. Norton, 2000 | composer.bach: career, contrapuntal output, "learned musician" reading | copyrighted publication; cited only, no text reproduced; bibliographic record only (catalogue / publisher / reviews); full text not consulted | 2026-12-09 | no |
| SRC-RIEMENSCHNEIDER-1941 | J. S. Bach, *371 Harmonized Chorales and 69 Chorale Melodies with Figured Bass*, ed. Albert Riemenschneider. New York: G. Schirmer, 1941 | composer.bach.chorales: the chorale collection and its standard numbering | copyrighted publication; cited only, no text reproduced; bibliographic record only (catalogue / publisher / reviews); full text not consulted | 2026-12-09 | no |
| SRC-LEDBETTER-2002 | David Ledbetter, *Bach's Well-tempered Clavier: The 48 Preludes and Fugues*. New Haven and London: Yale University Press, 2002 | composer.bach(.fugue): WTC, fugue procedures, temperament debate | copyrighted publication; cited only, no text reproduced; bibliographic record only (catalogue / publisher / reviews); full text not consulted | 2026-12-09 | no |
| SRC-HURON-2001 | David Huron, "Tone and Voice: A Derivation of the Rules of Voice-Leading from Perceptual Principles", *Music Perception* 19/1 (2001): 1–64, https://doi.org/10.1525/mp.2001.19.1.1 | composer.bach.chorales: voice-leading rules | copyrighted publication; cited only, no text reproduced; bibliographic record only (catalogue / publisher / reviews); full text not consulted | 2026-12-09 | no |
| SRC-MUSIC21-CORPUS | music21 core corpus, directory `bach` (four-part chorale encodings, MusicXML), PyPI package `music21==10.5.2`, https://github.com/cuthbertLab/music21 | composer.bach.chorales: all measured statistics (`scripts/knowledge/derive_bach_chorale_stats.py`) | music21 code BSD-3-Clause; corpus per music21 `corpus/license.txt`: encodings distributed with the encoders' permission, music believed public domain, some encodings may restrict commercial use; the bach files carry no embedded licence (ADR-0007) | 2026-12-09 | derived data only — `src/musicascript/knowledge/data/derived/bach-chorales-music21.json` (aggregate counts; no notes, no scores) |
| SRC-CUTHBERT-ARIZA-2010 | Michael Scott Cuthbert and Christopher Ariza, "music21: A Toolkit for Computer-Aided Musicology and Symbolic Music Data", *Proc. 11th ISMIR* (Utrecht, 2010): 637–642, https://ismir2010.ismir.net/proceedings/ismir2010-108.pdf | the toolkit used to read SRC-MUSIC21-CORPUS | author manuscript CC BY-NC-SA 3.0 (MIT DSpace); cited only | 2026-12-09 | no |
| SRC-CLARKE-2024 | David Clarke (music by Vijay Rajput), *Rāgs Around the Clock: A Handbook for North Indian Classical Music, with Online Recordings in the Khayāl Style*. Cambridge, UK: Open Book Publishers, 2024, https://doi.org/10.11647/OBP.0313 | culture.hindustani(.raga.*): svaras, rāg specifications (Yaman, Bhairav, Bhīmpalāsī), tāl, tānpurā, samay, ornaments; `musicascript.theory.hindustani.RAGAS` | CC BY-NC-SA 4.0 (stated in each chapter PDF); chapters 1, 2, 4 read in full; our own summaries and section locators only, no text or notation reproduced | 2026-12-09 | no |
| SRC-SRINIVASAMURTHY-2017 | Ajay Srinivasamurthy, Andre Holzapfel, Kaustuv Kanti Ganguli and Xavier Serra, "Aspects of Tempo and Rhythmic Elaboration in Hindustani Music: A Corpus Study", *Frontiers in Digital Humanities* 4 (2017): article 20, https://doi.org/10.3389/fdigh.2017.00020 | culture.hindustani: tāl structure (Table 1, Table 2), lay; `musicascript.theory.hindustani.TALAS` | CC BY (stated in the article); read in full; the CompMusic recordings it analyses were not used | 2026-12-09 | no |
| SRC-SERRA-2011 | Joan Serrà, Gopala K. Koduri, Marius Miron and Xavier Serra, "Assessing the Tuning of Sung Indian Classical Music", *Proc. 12th ISMIR* (Miami, 2011): 157–162, https://archives.ismir.net/ismir2011/paper/000008.pdf | culture.hindustani: intonation practice vs 12-EDO and 5-limit JI, śruti evidence, harmonium hypothesis | © 2011 ISMIR, copies for personal/classroom use (notice on the paper); read in full; cited only | 2026-12-09 | no |
| SRC-JAIRAZBHOY-STONE-1963 | N. A. Jairazbhoy and A. W. Stone, "Intonation in Present-Day North Indian Classical Music", *Bulletin of the School of Oriental and African Studies* 26/1 (1963): 119–132, https://doi.org/10.1017/S0041977X00074309 | culture.hindustani: theory vs measured intonation, harmonium | copyrighted publication; cited only, no text reproduced; bibliographic record and publisher extract/footnotes only; full text not consulted | 2026-12-09 | no |
| SRC-RAO-VANDERMEER-2010 | Suvarnalata Rao and Wim van der Meer, "The Construction, Reconstruction, and Deconstruction of Shruti", in J. Bor, F. Delvoye, J. Harvey and E. te Nijenhuis (eds), *Hindustani Music: Thirteenth to Twentieth Centuries*. New Delhi: Manohar, 2010, 673–696, https://hdl.handle.net/11245/1.286708 | culture.hindustani: śruti theory vs practice (contested claim) | copyrighted publication; cited only, no text reproduced; bibliographic record only (the open-access PDF's text could not be extracted); full text not consulted | 2026-12-09 | no |
| SRC-MIDYA-2015 | Vishal Midya, "On Mathematical Functions for Theoretical and Experimental Distributions for Shrutis (Micro Tonal Intervals) and Their Application in Hindustani Music", arXiv:1502.03679 (2015), https://arxiv.org/abs/1502.03679 | culture.hindustani: theoretical vs experimental śruti distributions | arXiv non-exclusive distribution licence 1.0; abstract and introduction read; no ratios taken (tables not extractable) | 2026-12-09 | no |
| SRC-CLAYTON-2000 | Martin Clayton, *Time in Indian Music: Rhythm, Metre, and Form in North Indian Rāg Performance*. Oxford and New York: Oxford University Press, 2000 | culture.hindustani: tāl as cyclic metre | copyrighted publication; cited only, no text reproduced; bibliographic record only (catalogue / publisher / reviews); full text not consulted | 2026-12-09 | no |
| SRC-KAUFMANN-1968 | Walter Kaufmann, *The Ragas of North India*. Bloomington: Indiana University Press, 1968 (repr. New York: Da Capo, 1984) | culture.hindustani: ṭhāṭ classification as organising scheme | copyrighted publication; cited only, no text reproduced; bibliographic record and table of contents only; full text not consulted | 2026-12-09 | no |
| SRC-IGNOU-RAGA-UNIT | Indira Gandhi National Open University, "Unit 1: Raga" (course unit), eGyanKosh, https://egyankosh.ac.in/bitstream/123456789/47383/1/Unit-1.pdf | culture.hindustani(.raga.yaman, .raga.bhairav): ṭhāṭ list, vādī/saṃvādī, āroh/avroh, pakaḍ, singing time (second source; disagreement on Bhairav's vādī recorded) | no licence statement in the PDF; repository terms not checked (record page not loadable); read in full; cited only, no text reproduced | 2026-12-09 | no |

Fields: stable ID (`SRC-0001`), full citation or URL, what it supports (profile + feature), license or
terms as stated by the provider, access date (YYYY-MM-DD), and whether any file is stored (normally "no — derived data only").

## Knowledge profile sources

Sources cited by knowledge profiles are also kept machine-readably in a source registry
(`src/musicascript/knowledge/data/sources.yaml` for built-in profiles; format in
[KNOWLEDGE_PROFILES.md](KNOWLEDGE_PROFILES.md)). Rules:

- Each registry entry records id, type, title, author, year, publisher and/or URL,
  license / usage terms and retrieval date.
- Every id in the built-in registry must have a row in the table above with the same id; a
  test (`tests/test_knowledge_profiles.py`) fails otherwise.
- `musica profiles validate` fails if any claim cites an id missing from the loaded registries.
- `type: synthetic-test` (ids `TEST-*`) is reserved for test fixtures under `tests/fixtures/`
  and is rejected in the built-in registry. Those fixtures describe no real person or work.
- Profiles contain our own summaries with citations only — never copied text, scores or
  recordings.

Issue #17 added the Machaut and Bach sources above. For the publications, what was accessed
is the bibliographic record (library catalogues, publisher/journal listings, published
reviews), not the full text; the profiles therefore cite them only for broad, well-known
content, with no quotations or page numbers. The music21 corpus was read in full on the local
machine; only aggregate statistics are stored (reproduction command and corpus fingerprint in
the derived file; decision in [ADR-0007](adr/0007-music21-corpus-for-derived-statistics.md)).
No openly licensed machine-readable Machaut corpus was used. The IMSLP metadata on external
storage was not used for these profiles.

Issue #19 added the Hindustani sources above. Clarke 2024 (chapters 1, 2, 4), Srinivasamurthy
et al. 2017, Serrà et al. 2011 and the IGNOU unit were read in full; the others only as
records, abstracts or publisher extracts and are cited for broad content without page
numbers. **CompMusic / Dunya:** not used. The Dunya site returned HTTP 503 on 2026-12-09, so
its terms could not be checked, and the Hindustani collection described in
SRC-SRINIVASAMURTHY-2017 consists of commercial releases; tests use no network and no
dataset. The 5-limit just-intonation svara ratios in `musicascript.theory.hindustani` are
MusicaScript's own model (products of 2, 3 and 5), not data from a source; no 22-śruti ratio
set is shipped.
