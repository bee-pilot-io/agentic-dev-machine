# Specs

Eine Datei pro Feature, gruppiert nach Epic:

```
specs/
  <epic-slug>/
    _epic.md
    <feature-slug>.md
```

| Status | Bedeutung | Nächster Schritt |
|---|---|---|
| `draft` | In Arbeit | Ausarbeiten mit Claude Desktop |
| `in-review` | Offene Fragen vorhanden | Fragen beantworten |
| `approved` | Vom Menschen freigegeben, keine offenen Fragen | Spec-Sync nach ADO |
| `synced` | Items in ADO angelegt | Im Board einplanen, Stories auf `Ready for Agent` |
| `done` | Alle Stories `Closed` | – |

Der Spec-Sync nach ADO ist in **jedem** Status erlaubt (Items entstehen im Backlog als `New`). Specs dürfen auch außerhalb von Git liegen; Regeln dazu in `flow/02-spec-phase.md`.

Ein ausgefülltes Beispiel liegt in [`_beispiel/`](_beispiel/). Ordner mit führendem `_` werden nie synchronisiert.

Ablauf und Regeln: [`../flow/02-spec-phase.md`](../flow/02-spec-phase.md)
