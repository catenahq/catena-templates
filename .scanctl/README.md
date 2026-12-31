# scanctl baseline

`baseline.sarif` holds the security findings of this catalog that a person has
reviewed and accepted. How a baseline works, and when an entry goes stale, is in
[catenahq/scanctl's README](https://github.com/catenahq/scanctl#committed-baseline-optional);
this file says what is accepted here and why.

- **GHSA-fmhr-2h97-2qjq**, `rubyzip` in `chatwoot/chatwoot`: a crafted zip
  exhausts the memory of a program that reads it. Chatwoot only writes archives
  with the gem (`Zip::OutputStream` in
  `app/services/data_exports/conversations/file_writer.rb`), so no file a user
  sends reaches the flaw. Delete the entry with the bump to a Chatwoot image that
  holds `rubyzip` 3.9.0 or newer.
- **46 findings in Immich v3.4.3**: 33 in `ghcr.io/immich-app/immich-server`
  (`restic`, `restic-proxy`, `tar`, `es-toolkit`, `undici`) and 13 in
  `ghcr.io/immich-app/immich-machine-learning` (Debian's `apt`, OpenSSL and
  `login.defs`; Python's `msgpack`, `setuptools` and `urllib3`). They are accepted
  because this version fixes a critical remote code execution on upload, and no
  3.x image is free of them. Whether Immich's use of these packages reaches the
  flaws is not established. Delete each entry with the bump to an Immich image
  that no longer has its finding.
