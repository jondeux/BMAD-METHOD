# Install the Autonomous Delivery candidate

The candidate supports Python 3.11 or later on a POSIX host. Native delivery also requires `uv` and an authorized agent with the workflow tools and review capabilities. The existing run and receipt contract is in `bmad-deliver/references/run-record.md`.

Verify the archive's published SHA-256 before extracting it into a new directory. Run the extracted release's own `bmad-deliver/scripts/check_install.py` before use. Install this candidate alongside previous releases. Saved runs retain absolute worker paths and must keep access to the runtime that created their attempts.

# Rebuild

Run `python3 -B build.py /tmp/delivery-candidate.zip` from the package source. Add `--plugin` for the portable layout. Extract `bmad-deliver/assets/native/SOURCE.json` from the matching archive and pass it as `--inputs` to reproduce the build. The package source includes the verified legacy workflow inputs described by `pinned-inputs.json`. A missing or modified pinned input fails the build before it writes an archive.

This candidate preserves v0.4.1 delivery behavior. Its supported routes and limitations are in `bmad-deliver/references/intake-routes.json` and the included run and native-host references.
