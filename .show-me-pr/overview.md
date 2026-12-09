---
title: The old CMS import is deleted, along with the Mongo driver only it used
summary: The rescue app no longer ships the one-off importer for the old rcj-rescue-cms data. Its tests, the Mongo driver and the unused RescueRun.external_ref column go with it.
---

## Explain it to a five-year-old

Imagine a moving truck that carried toys from the old house to the new one. All the toys arrived, so nobody needs the truck any more. We put the truck away, and the key to the truck's garage too.

In the app, the "truck" is a command that copied runs out of the old CMS database. That job is finished, so the command and the driver it needed are gone.

```mermaid
flowchart LR
  old["Old CMS database"] -- copied once --> new["Scoreboard"]
  cmd["import_cms command"] -. no longer shipped .-> old
  class cmd removed
  classDef removed fill:#ffe3e3,stroke:#c92a2a
```

Red is what was removed.

## Explain it to a junior developer

`rescue/management/commands/import_cms.py` read a Mongo database through `pymongo` and wrote `RescueRun` rows, keeping the CMS id in `RescueRun.external_ref`. Nothing else imported `pymongo`, so `pymongo` leaves `pyproject.toml`, and `dnspython` leaves `uv.lock` with it. The command's test file is deleted, and its row in the `COMMANDS` table of `core/tests/test_archive.py` goes, because that table must list every management command.

The second commit also drops `RescueRun.external_ref` from `rescue/models.py` and from `rescue/migrations/0001_initial.py`, because nothing read or wrote it any more.

```mermaid
flowchart TD
  cmd["import_cms.py"] --> mongo["pymongo"]
  mongo --> dns["dnspython"]
  cmd --> ref["RescueRun.external_ref"]
  tests["test_import_cms.py"] --> mm["mongomock"]
  tests --> cmd
  arch["test_archive.py COMMANDS"] --> cmd
  class cmd,mongo,dns,ref,tests,arch removed
  class mm kept
  classDef removed fill:#ffe3e3,stroke:#c92a2a
  classDef kept fill:#fff3bf,stroke:#e67700
```

Red is removed. Yellow is still in `pyproject.toml` although only the deleted test used it.

## The critical part

The risky part is the schema. The field is removed from `0001_initial` itself, not through a new migration. A database that already applied `0001` keeps the `external_ref` column as NOT NULL with no default, and `migrate` reports nothing to do, so such a database needs to be wiped or edited by hand. `docs/deploy.md` has a note for earlier folds of this kind and none for this one.

```mermaid
flowchart TD
  fresh["Fresh database"] --> mig["migrate runs 0001 without the column"] --> ok["Matches the model"]
  kept["Database that applied the old 0001"] --> nomig["migrate: nothing to apply"] --> col["external_ref stays, NOT NULL, no default"]
  col --> miss["Model no longer fills it"]
  class col,miss added
  classDef added fill:#fff3bf,stroke:#e67700
```

## Surprise

The change is mostly one thing: a lot of lines leave and no behavior a user can reach changes. The map JSON import and export, Save As and score sheets stay, because they never used the importer.

```mermaid
flowchart LR
  subgraph stays["Kept"]
    maps["Map JSON import and export"]
    saveas["Save As"]
    sheets["Score sheets"]
  end
  subgraph goes["Removed"]
    cms["import_cms and its tests"]
    drv["pymongo and dnspython"]
    ext["RescueRun.external_ref"]
  end
  class cms,drv,ext removed
  classDef removed fill:#ffe3e3,stroke:#c92a2a
```
