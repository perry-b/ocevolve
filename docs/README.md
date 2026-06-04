# ocevolve documentation

- **[ARCHITECTURE.md](ARCHITECTURE.md)** — the main document: what ocevolve is,
  the core principles, the big-picture data flow, the iteration lifecycle, the
  quality-diversity model, fitness, anti-cheat, sandboxing, and where state
  lives.
- **[INTERNALS.md](INTERNALS.md)** — supporting technical reference:
  module-by-module APIs, the full config field reference, the git ref layout,
  the database adapter + vendored OpenEvolve mapping, the event schema, and the
  rejection taxonomy.
- **[USER_GUIDE.md](USER_GUIDE.md)** — install, write a target, configure, run,
  read the results, tune, sandbox, troubleshoot, and clean up.

Project-root references: `DESIGN.md` (original design record and the
non-negotiable constraints), `config.example.yaml` (annotated config).

## License

The documentation and the ocevolve source are released under the Apache License
2.0 (see `../LICENSE`). The engine also vendors a subset of OpenEvolve, itself
Apache-2.0 (`../src/ocevolve/_vendor/openevolve/`); see `../NOTICE` for
third-party attribution.
