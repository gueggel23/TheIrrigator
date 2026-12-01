# TheIrrigator

Bewässerungssteuerung im Stil von OpenSprinkler, direkt als Custom Integration in Home Assistant.
Die gesamte Logik (Programme, Warteschlange, Gruppen, Master/Pumpe, Pause, Regenverzögerung,
Wasserlevel) läuft in HA. Die Ventile schaltet sie über vorhandene HA-Entitäten, gedacht vor allem
für **MySensors-Knoten** (`switch` mit S_SPRINKLER oder S_BINARY), aber auch ESPHome, Shelly,
Zigbee oder `valve`-Entitäten.

Stand: **Meilenstein 1 (Kern und MVP)**. Wetter- und Bodenbilanz, Durchflussüberwachung und
Zisterne folgen in den nächsten Meilensteinen (siehe Plan-Dokument).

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

**Gruppen:** Zonen derselben Gruppe laufen nacheinander (Grenze 1), außer die Gruppe erlaubt mehr.
Gruppe `P` läuft immer parallel. Die globale Obergrenze begrenzt alle Zonen zusammen, z. B. auf
die Leistung der Pumpe.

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

## Aktionen

`theirrigator.run_program`, `run_zones`, `stop`, `pause`, `resume`, `set_rain_delay`.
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
