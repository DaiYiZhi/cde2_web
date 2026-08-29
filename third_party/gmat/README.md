# NASA GMAT R2026a distribution metadata

This directory does not contain or redistribute a GMAT binary installation. It
contains only the pinned metadata used to download and validate the Windows
x86-64 GMAT R2026a distribution.

`R2026a.manifest.json` records the expected archive name, official SourceForge
download URL, byte length, SHA-256 digest, Python 3.11 binding, core DLLs, and
startup files required by the CDE2 Windows worker.

The installed GMAT runtime, worker Conda environment, download cache, generated
worker payload, and authentication token remain outside the source repository
under the current Windows user's CDE2 application-data directories. They must
not be committed or included in a CDE2 source release.

Upstream release references:

- NASA GMAT R2026a release: <https://github.com/nasa/GMAT/releases/tag/R2026a>
- Official SourceForge distribution directory: <https://sourceforge.net/projects/gmat/files/GMAT/GMAT-R2026a/>

GMAT's upstream distribution and release materials remain authoritative for
its licensing and redistribution terms.

