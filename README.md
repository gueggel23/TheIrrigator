# TheIrrigator

Bewässerungssteuerung im Stil von OpenSprinkler, direkt als Custom Integration in Home Assistant.
Die gesamte Logik (Programme, Warteschlange, Gruppen, Master/Pumpe, Pause, Regenverzögerung,
Wasserlevel) läuft in HA. Die Ventile schaltet sie über vorhandene HA-Entitäten, gedacht vor allem
für **MySensors-Knoten** (`switch` mit S_SPRINKLER oder S_BINARY), aber auch ESPHome, Shelly,
Zigbee oder `valve`-Entitäten.

Stand: **Meilenstein 4 (Komfort)**. Alle geplanten Meilensteine sind umgesetzt; eine
Veröffentlichung über HACS ist vorbereitet (`hacs.json`), aber noch nicht erfolgt.

## Installation

1. Ordner `custom_components/theirrigator` nach `config/custom_components/` kopieren
   (oder später über HACS als benutzerdefiniertes Repository hinzufügen).
2. Home Assistant neu starten.
3. *Einstellungen → Geräte & Dienste → Integration hinzufügen → TheIrrigator*.
4. Über **Konfigurieren** Zonen, Hauptventil/Pumpe, Programme und Einstellungen anlegen.

## Konfiguration

| Menüpunkt | Inhalt |
| --- | --- |
| Zonen hinzufügen | mehrere Ausgänge auf einmal wählen (z. B. alle 48 MySensors-Schalter), Standard-Laufzeit, Gruppe |
| Zone bearbeiten | Name, Ausgang, Laufzeit, Gruppe, Regenverzögerung ignorieren, zugeordnete Master |
| Programm | Tage (weekly, interval, odd, even, monthday, single), Startzeiten wie `06:00, sunrise-30, sunset+15`, Zonen, Laufzeit, Wiederholungen, aktiver Zeitraum `MM-TT` |
| Hauptventil / Pumpe | bis zu 2 Master mit Ein-/Aus-Versatz in Sekunden |
| Einstellungen | Zonen gleichzeitig je Gruppe (`A=1, B=2`), globale Obergrenze, Pause zwischen Zonen, Abstand zwischen Funkbefehlen, Bestätigungszeit |

| Wetter und Wasserbilanz | Wetter-Entität, lokale Sensoren (Temperatur, Feuchte, Wind, Strahlung, Regen), Messhöhe Wind, Wasserlevel automatisch aus ETo |
| Sperrregeln | Regenvorhersage 24 h, Mindesttemperatur, Wind, eigene Regeln wie `binary_sensor.gartenparty == on` |

**Gruppen:** Zonen derselben Gruppe laufen nacheinander (Grenze 1), außer die Gruppe erlaubt mehr.
Gruppe `P` läuft immer parallel. Die globale Obergrenze begrenzt alle Zonen zusammen, z. B. auf
die Leistung der Pumpe.

## Wasserbilanz (Meilenstein 2)

Jede Zone hat einen Bodenspeicher. Kurz nach Mitternacht wird der Vortag gebucht:
Verdunstung ETo (FAO-56 Penman-Monteith, ohne Feuchte/Wind nach Hargreaves) × Pflanzenfaktor ×
Sonnenfaktor erhöht das Defizit, wirksamer Regen senkt es. Jeder Lauf zieht die ausgebrachte Menge
(Laufzeit × Niederschlagsrate × Wirkungsgrad) wieder ab.

* **Programm-Modus `balance`:** gießt nur Zonen, deren Defizit die Schwelle erreicht, und füllt
  genau das Defizit auf (begrenzt durch die maximale Laufzeit).
* **Programm-Modus `fixed`:** feste Minuten × Wasserlevel wie bei OpenSprinkler. Mit
  „Wasserlevel automatisch aus ETo“ folgt das Wasserlevel dem Vortag (ETo-Methode).
* **Bodenfeuchte:** liegt der Sensorwert einer Zone über dem Zielwert, wird sie bei geplanten
  Läufen übersprungen. Werte älter als 6 Stunden werden ignoriert.
* **Sperrregeln** halten geplante Läufe zurück, manuelle Starts nicht.
* Bepflanzungs-Voreinstellungen: lawn, beds, shrubs, vegetables, drip.

## Durchfluss und Leckerkennung (Meilenstein 3)

Unter *Konfigurieren → Durchfluss und Leckerkennung* einen Durchflusssensor wählen (L/min, m³/h
oder gal/min). Alle 15 Sekunden wird gemessen:

* **Lernen:** Läuft eine Zone allein, wird ihr normaler Durchfluss gelernt (gleitender Mittelwert).
  Nach Düsenwechsel mit `theirrigator.reset_flow` und `alarms_only: false` neu lernen lassen.
* **Zu viel Durchfluss** (Rohrbruch, abgerissener Regner): Alarm, Reparaturhinweis, die Zonen
  werden gestoppt (abschaltbar).
* **Zu wenig Durchfluss** (Ventil öffnet nicht, Filter zu): Alarm und Reparaturhinweis.
* **Leck:** Wasser fließt, obwohl alle Zonen zu sind.
* **Verbrauch:** Liter je Zone und gesamt als Sensoren mit Geräteklasse *Wasser*, direkt im
  Energie-Dashboard nutzbar.

Ereignis `theirrigator_flow_alarm` mit `kind` (`high_flow`, `low_flow`, `leak`), Zonen und Messwerten.

## Wasserquelle, Verbrauch und Kosten (Meilenstein 4)

Unter *Wasserquelle und Kosten* den Füllstand der Zisterne, den Mindeststand, die Hysterese, den
Master, der die Zisternenpumpe ist, und optional ein Umschaltventil für Netzwasser eintragen.

* Fällt der Stand unter den Mindeststand, bleibt die Pumpe aus und das Netzventil übernimmt
  (Ereignis `theirrigator_source_changed`). Ohne Netzventil stoppt die Bewässerung sofort
  (Trockenlaufschutz) und geplante Läufe werden gesperrt.
* Zurück zur Zisterne geht es ab Mindeststand + Hysterese.
* Verbrauch je Quelle: Laufzeit × gelernter Durchfluss (sonst Durchfluss laut Datenblatt der
  Zone). Ein Lauf wird beim Ende der Quelle zugerechnet, die dann aktiv ist.
* `sensor.<name>_water_cost` = Netzwasser × Preis pro m³ in der HA-Währung.

## Saison

* **Monatsfaktoren** (z. B. `4:60, 5:80, 9:70`) skalieren Programme mit Wasserlevel.
* **Winterbetrieb:** Zeitraum MM-TT und/oder `switch.<name>_winter_mode` sperrt geplante Läufe.
* **Erlaubte Zeiten:** geplante Starts nur im Fenster, z. B. 18:00 bis 10:00 (Auflagen der Gemeinde).
* **Anwachsen nach Neusaat:** `theirrigator.start_grow_in` mit Zonen und Tagen; Bilanz-Programme
  rechnen dann mit halber Wurzeltiefe und gießen ab 20 % Defizit, also wenig und oft.

## Kalender und Karte

`calendar.<name>_watering_schedule` zeigt alle geplanten Programmläufe mit berechnetem Ende
(Gruppen, Wasserlevel und Wasserbilanz berücksichtigt) sowie die laufende Warteschlange.

Die Lovelace-Karte wird automatisch geladen:

```yaml
type: custom:theirrigator-card
entity: sensor.garten_status   # optional, sonst die erste Steuerung
title: Garten                  # optional
```

Sie zeigt Status, Sperrgründe, Durchflussalarme, Wasserlevel, Programme mit nächstem Lauf und
alle Zonen mit Restzeit und Defizit-Balken (Strich = Bewässerungsschwelle). Zonen lassen sich
direkt starten und stoppen.

## Entitäten

| Entität | Zweck |
| --- | --- |
| `valve.<name>_<zone>` | je Zone; Öffnen startet die Zone mit Standard-Laufzeit vorne in der Warteschlange, Schließen stoppt sie. Attribute: Restzeit, Start, Ende, Programm |
| `switch.<name>_schedules_enabled` | Zeitpläne global an/aus |
| `switch.<name>_<programm>` | Programm an/aus |
| `switch.<name>_<zone>_enabled` | Zone an/aus (Konfiguration) |
| `button.<name>_run_<programm>`, `button.<name>_stop_all` | Programm starten, alles stoppen |
| `number.<name>_water_level` | Wasserlevel 0 bis 250 %, gilt für Programme mit „Wasserlevel anwenden“ |
| `sensor.<name>_status` | `idle`, `watering`, `paused`, `rain_delay`, `disabled` |
| `sensor.<name>_rain_delay_until`, `sensor.<name>_<programm>_next_run` | Zeitstempel |
| `sensor.<name>_<zone>_water_deficit` | Wasserdefizit der Zone in mm, Attribute: Schwelle, berechnete Laufzeit, Bodenfeuchte |
| `sensor.<name>_eto_yesterday` | ETo des Vortags in mm, Attribute: Regen, Tmin, Tmax |
| `binary_sensor.<name>_restricted` | Sperre aktiv, Attribut `reasons` |
| `binary_sensor.<name>_flow_alarm` | Durchflussalarm, Attribut `alarms` |
| `sensor.<name>_<zone>_water_used`, `sensor.<name>_total_water_used` | Wasserverbrauch in L, gelernter Durchfluss |
| `calendar.<name>_watering_schedule` | geplante Läufe |
| `sensor.<name>_water_source` | `cistern`, `mains`, `empty`, `none`, Attribut Füllstand |
| `sensor.<name>_irrigation_water`, `_water_from_cistern`, `_water_from_mains` | Verbrauch in L |
| `sensor.<name>_water_cost` | Kosten Netzwasser |
| `switch.<name>_winter_mode` | Winterbetrieb |

## Aktionen

`theirrigator.run_program`, `run_zones`, `stop`, `pause`, `resume`, `set_rain_delay`,
`set_water_deficit` (z. B. 0 nach Starkregen), `reset_flow`, `start_grow_in`.
Zonen können als Zonen-Ventil, als Ausgangs-Entität oder per Name angegeben werden.
`mode` ist `append` (hinten anstellen), `front` (vorne einreihen) oder `replace` (alles andere stoppen).

## Ereignisse

`theirrigator_program_started`, `theirrigator_zone_started`, `theirrigator_zone_finished`,
`theirrigator_output_error`.

## MySensors-Hinweise

* Die MySensors-Integration ohne optimistischen Modus betreiben: Der Knoten meldet seinen Zustand
  zurück, und TheIrrigator prüft nach der Bestätigungszeit, ob der Ausgang wirklich geschaltet hat.
  Wenn nicht, wird einmal wiederholt und danach ein Reparaturhinweis in HA angelegt.
* Befehle gehen mit Abstand (Standard 300 ms) raus, damit das Gateway nichts verliert.
* Die Knoten sollten eine eigene Maximallaufzeit haben (Watchdog), falls HA oder Funk ausfallen.

## Verhalten bei Neustart

Warteschlange, Pause, Wasserlevel, Regenverzögerung und Schalterzustände werden gespeichert.
Nach einem Neustart laufen begonnene Zonen mit der Restzeit weiter; abgelaufene werden verworfen.
Verpasste Programmstarts werden nicht nachgeholt.

## Unterschiede zu OpenSprinkler

* beliebig viele Zonen, Programme und Gruppen; Gruppen mit wählbarer Parallelität
* globale Obergrenze gleichzeitiger Zonen
* Schaltbestätigung und Reparaturhinweise statt stillem Fehler
* Steuerung und Automationen vollständig in HA

## Entwicklung

```bash
pip install -r requirements_test.txt
pytest -q
```

Der Kern (`custom_components/theirrigator/core/`) hat keine HA-Abhängigkeit und ist separat
getestet; `tests/test_integration.py` testet die Integration in einer echten HA-Instanz.
