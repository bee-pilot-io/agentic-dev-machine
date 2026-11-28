---
id: _beispiel/kontaktformular
title: Kontaktanfrage über die Website stellen
status: approved
owner: Alex
bounded_context: Kommunikation
target_repos: [webshop.example]
ado:
  epic: null
  feature: null
  stories: {}
---

# Kontaktanfrage über die Website stellen

> **Beispiel-Spec.** Zeigt, wie eine fertige Spec aussieht. Wird nicht synchronisiert.

## 1. Ziel
Besucher sollen ohne E-Mail-Programm eine Anfrage an uns senden können. Erfolg: Anfragen kommen vollständig und spamfrei im Postfach an; die Abbruchrate im Formular liegt unter 30 %.

## 2. Kontext
Bisher gibt es nur eine `mailto:`-Adresse. Anfragen gehen verloren, und wir sehen nicht, wie viele es sind.

## 3. Glossar (Ubiquitous Language)
| Begriff | Bedeutung | Bezeichnung im Code |
|---|---|---|
| Kontaktanfrage | Eine vom Besucher abgeschickte Nachricht | `ContactRequest` |
| Absender | Name und E-Mail des Besuchers | `Sender` (Value Object) |
| Zustellung | Weiterleitung der Anfrage an das Team-Postfach | `deliver()` |

## 4. Domänenmodell
- **Aggregate `ContactRequest`** – Invarianten: Nachricht 10–2000 Zeichen; Absender gültig; nach Zustellung unveränderlich.
- **Value Object `Sender`** – Name 2–100 Zeichen, E-Mail RFC-5322-gültig.
- **Domain Event `ContactRequestSubmitted`** – Inhalt: id, sender, message, submittedAt.

## 5. Fachliche Regeln
- R1: Pro E-Mail-Adresse höchstens 3 Anfragen pro Stunde.
- R2: Der Besucher erhält nach dem Absenden eine Bestätigung auf der Seite, keine E-Mail.
- R3: Anfragen werden 90 Tage gespeichert und danach gelöscht.

## 6. Technische Vorgaben
- Zustellung an `kontakt@webshop.example`.

## 7. Security & Datenschutz
Name, E-Mail und Nachricht sind personenbezogen. Einwilligungs-Checkbox mit Link zur Datenschutzerklärung ist Pflicht. Keine Speicherung der IP-Adresse über 24 h hinaus.

## 8. Out of Scope
- Dateianhänge
- Automatische Antwort-E-Mail an den Besucher
- Ticketsystem-Anbindung

## 9. Stories

### S1 – Kontaktanfrage absenden
- **Typ:** User Story
- **Autonomy Level:** Autonomous
- **depends_on:** []
- **Beschreibung:** Als Besucher möchte ich über ein Formular eine Anfrage senden, damit ich ohne E-Mail-Programm Kontakt aufnehmen kann.
- **Akzeptanzkriterien:**
  - [ ] AC1: Given gültige Eingaben und Einwilligung, When ich absende, Then sehe ich eine Bestätigung und das Event `ContactRequestSubmitted` wird erzeugt.
  - [ ] AC2: Given eine Nachricht unter 10 Zeichen, When ich absende, Then sehe ich eine Fehlermeldung am Feld und nichts wird gespeichert.
  - [ ] AC3: Given keine Einwilligung, When ich absende, Then wird die Anfrage abgelehnt.
  - [ ] AC4: Given 3 Anfragen derselben E-Mail in der letzten Stunde, When eine vierte kommt, Then wird sie mit Hinweis abgelehnt.

### S2 – Kontaktanfrage zustellen
- **Typ:** User Story
- **Autonomy Level:** Autonomous
- **depends_on:** [S1]
- **Beschreibung:** Als Team möchte ich jede Anfrage im Postfach erhalten, damit wir antworten können.
- **Akzeptanzkriterien:**
  - [ ] AC1: Given ein `ContactRequestSubmitted`-Event, When es verarbeitet wird, Then geht eine E-Mail mit Name, E-Mail und Nachricht an `kontakt@webshop.example`.
  - [ ] AC2: Given der Mailversand schlägt fehl, When verarbeitet wird, Then wird bis zu 3-mal mit Backoff wiederholt und danach ein Fehler geloggt (ohne Nachrichtentext).

## 10. Offene Fragen
| # | Frage | Antwort | eingearbeitet |
|---|---|---|---|
| 1 | Bestätigung per E-Mail an den Besucher? | Nein (R2) | ✅ |
| 2 | Wie lange speichern? | 90 Tage (R3) | ✅ |

## 11. Änderungshistorie
| Datum | Änderung | Wer |
|---|---|---|
| 2026-11-08 | Beispiel angelegt | Claude |
