# Rendelésrögzítő agent – telepítési útmutató (Windows)

**Mit csinál:** percenként megnézi a Gmail fiókot, és ha jön „Sikeres telefonos értékesítés” tárgyú levél, letölti a benne linkelt hangfelvételt, leírja szöveggé (Whisper), a Claude kiszedi belőle a rendelési adatokat (név, cím, telefon, termékek…), és egy új sort ír a Google táblázatba. Minden levelet csak egyszer dolgoz fel, a hibákat naplózza.

> ⚠️ A **[TIPP]** jelölésű beállítások a `config.example.yaml`-ban feltételezések. A minta levél és hangfájl alapján kell pontosítani őket (tárgy szűrő, link-minta, mezők).

---

> **Béta verzió (0.1.0-beta).** Minden, ami a minta levéltől, hangfájltól és táblázattól függ (tárgy szűrő, hanglink felismerése, mezők és oszlopok), a `config.yaml` fájlban van, az exe-n kívül. Ezek módosításához nem kell új programverzió: elég a fájlt szerkeszteni és újraindítani az agentet.

## 0. Gyors út: telepítő (Python nélkül, ügyfélgépre ajánlott)

1. Futtasd a `RendelesAgent-Telepito-<verzió>.exe` fájlt. Ez a `C:\RendelesAgent` mappába telepít, és beállítja, hogy bejelentkezéskor a háttérben magától induljon.
2. A `C:\RendelesAgent\secrets` mappába tedd be ezt a 3 fájlt (lásd 2–4. lépés, hogyan készülnek):
   - `gmail_credentials.json`
   - `google_service_account.json`
   - `anthropic_api_key.txt` (egyetlen sor: a Claude API kulcs)
3. Start menü → **Rendelésrögzítő → Beállítások szerkesztése**: írd be a táblázat azonosítóját (`spreadsheet_id`) és az indulás napját (`start_date`).
4. Start menü → **Rendelésrögzítő → Beállítások ellenőrzése**: végigpróbálja a Gmailt (első alkalommal böngészőben jóvá kell hagyni), a táblázatot, a Claude-ot, és letölti a beszédfelismerő modellt. A végén mindennél „OK”-t kell látni.
5. Jelentkezz ki és be (vagy indítsd újra a gépet): az agent elindul a háttérben. A működést a **Naplók** mappában (`agent.log`) lehet követni.

**Frissítés:** az új telepítőt egyszerűen futtasd le a régi fölé. A `config.yaml`, a kulcsok, az állapot és a naplók megmaradnak.

Az 1., 6. és 7. lépés csak akkor kell, ha a telepítő helyett forráskódból futtatod.

## 1. Python telepítése (csak forráskódos futtatáshoz)

1. Töltsd le a Python 3.11 vagy 3.12 verziót: https://www.python.org/downloads/windows/
2. Telepítéskor pipáld be: **„Add python.exe to PATH”**.
3. Másold a `rendeles-agent` mappát a gépre, pl. `C:\rendeles-agent\`.
4. Nyiss parancssort (cmd) ebben a mappában, és futtasd:

```
cd C:\rendeles-agent
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
copy config.example.yaml config.yaml
mkdir secrets
```

## 2. Gmail hozzáférés (OAuth)

1. https://console.cloud.google.com/ → új projekt (pl. „Rendeles agent”).
2. **APIs & Services → Library**: kapcsold be a **Gmail API**-t és a **Google Sheets API**-t.
3. **OAuth consent screen** (Google Auth Platform): User type: *External*, töltsd ki a nevet/e-mailt. A **Test users** közé add hozzá azt a Gmail címet, amire a levelek jönnek.
   - Tipp: állítsd a publikálási státuszt **„In production”**-re (nem kell Google ellenőrzés saját használatra). Ha *Testing* marad, a bejelentkezés 7 naponta lejár.
4. **Credentials → Create credentials → OAuth client ID** → típus: **Desktop app**. Töltsd le a JSON-t, és mentsd ide: `secrets\gmail_credentials.json`.
5. Első indításkor (`python -m agent.main --once`) megnyílik a böngésző: jelentkezz be a Gmail fiókkal és engedélyezd. Ezután létrejön a `secrets\gmail_token.json`, többet nem kérdez.

A program **olvasni és címkézni** tud a fiókban (feldolgozott levelekre `Rendelés-feldolgozva` címkét tesz), törölni és levelet küldeni nem.

## 3. Google táblázat (Sheets) – service account

1. Ugyanabban a Google Cloud projektben: **Credentials → Create credentials → Service account** (név pl. „rendeles-iro”), szerepkör nem kell.
2. A service account → **Keys → Add key → JSON**. Mentsd ide: `secrets\google_service_account.json`.
3. A JSON-ban van egy `client_email` (pl. `rendeles-iro@...iam.gserviceaccount.com`). **Oszd meg a Google táblázatot ezzel a címmel, Szerkesztő joggal.**
4. A táblázat azonosítóját (URL-ben `/d/` és `/edit` közötti rész) írd be a `config.yaml`-ba: `output.google_sheets.spreadsheet_id`.
5. A fejlécet a program magától létrehozza, ha a munkalap üres.

**Excel Online (Microsoft 365) kell inkább?** Állítsd `output.type: excel_online`-ra; ehhez Azure alkalmazásregisztráció kell (ezt külön segítek beállítani, a kód váza kész). Átmenetileg `output.type: csv` is működik (`data\rendelesek.csv`, Excelben megnyitható).

## 4. Claude API kulcs

1. https://console.anthropic.com/ → **API Keys → Create key**. Tölts fel egyenleget (Billing).
2. Telepítős változatnál: mentsd a kulcsot a `secrets\anthropic_api_key.txt` fájlba (egy sor). Forráskódos futtatásnál add meg környezeti változóként (cmd-ben, egyszer):

```
setx ANTHROPIC_API_KEY "sk-ant-...ide-a-kulcs..."
```

Utána nyiss **új** parancssort. A kulcsot ne írd a config fájlba és ne küldd el senkinek chatben.

Költség hívásonként (kb. 5 perces beszélgetés): Opus 5.5 kb. 15–20 Ft, Sonnet 5.5 kb. 8–10 Ft, Haiku 5.5 1 Ft alatt. A modellt az `extraction.model` sorban lehet váltani.

## 4/B. API kulcs nélkül: Claude Code a saját előfizetéssel (saját gépes teszthez)

A `config.yaml`-ban `extraction.provider: claude_code` (ez az alapbeállítás a béta verzióban).
1. PowerShellben telepítsd a Claude Code-ot: `irm https://claude.ai/install.ps1 | iex`
2. Nyiss egy új PowerShell ablakot, írd be: `claude`, és jelentkezz be a Claude fiókoddal (egyszer kell).
   Utána az ablakot bezárhatod.
3. Ennyi: a program a `claude` paranccsal dolgozza fel a hívásokat, API kulcs nem kell.
   Ha a Claude Code nem elérhető, a sor a levél adataiból (Név, Cím, Ár) töltődik ki, „Bizonytalan” státusszal.

Éles, ügyfélgépes üzemhez a `provider: api` (4. pont) ajánlott.

## 5. Beszédfelismerés (Whisper)

Alapból **helyben fut** a gépen (`transcription.provider: local`), így a hangfelvétel nem kerül ki külső szolgáltatóhoz. Első indításkor letölti a modellt (~3 GB a `large-v3`).

- Erős gép / NVIDIA videókártya: `local_model: large-v3`, `device: cuda`, `compute_type: float16` → gyors, pontos.
- Átlagos irodai gép (csak CPU): `large-v3` pontos, de egy 5 perces hívás 5–15 percig is tarthat. Ha ez sok, próbáld a `medium`-ot.
- Alternatíva: `provider: openai` (OpenAI Whisper API, gyors, percenként kb. 2–3 Ft, de a hang kimegy az OpenAI-hoz; `pip install openai` és `OPENAI_API_KEY` kell).

## 6. Kipróbálás

1. **Teszt mód** (nincs Gmail, nincs hangfájl, kamu átirat → `data\rendelesek.csv`):
   ```
   teszt.bat
   ```
   Valódi Claude kinyeréssel (kell az API kulcs): `teszt.bat --real-claude`
2. **Egy éles kör**: `.venv\Scripts\python -m agent.main --once` – feldolgozza a még fel nem dolgozott leveleket (`lookback_days` napra visszamenőleg, de nem korábbiakat, mint a `start_date`), és kilép. Élesítés előtt állítsd a `start_date`-et a mai napra, ha a régi rendeléseket nem kell betölteni.
3. Nézd meg a táblázatot és a `logs\agent.log` fájlt.

## 7. Folyamatos futás (Feladatütemező)

1. Start menü → **Feladatütemező** (Task Scheduler) → **Feladat létrehozása…** (nem az „egyszerű”).
2. **Általános** fül: név: `Rendelés agent`; jelöld: *Futtatás akkor is, ha a felhasználó nincs bejelentkezve*; *Futtatás a legmagasabb jogosultsággal*.
3. **Eseményindítók** fül → Új → *Indításkor* (és ha akarod, még egy: *Bejelentkezéskor*).
4. **Műveletek** fül → Új → Program: `C:\rendeles-agent\start_agent.bat`, Kezdés helye: `C:\rendeles-agent`.
5. **Feltételek** fül: vedd ki a pipát a *Csak akkor indítsa, ha a számítógép hálózati tápellátásról működik* elől.
6. **Beállítások** fül: *Ha a feladat sikertelen, újraindítás 1 percenként, 999-szer*; vedd ki: *A feladat leállítása, ha tovább fut, mint…*.
7. Jobb klikk a feladaton → **Futtatás**, majd nézd a `logs\agent.log`-ot.

Fontos: a gép **ne menjen alvó módba** (Gépház → Rendszer → Energiagazdálkodás → Alvó állapot: Soha), különben a figyelés is szünetel. Ha a gép ki volt kapcsolva vagy aludt, bekapcsolás után a kimaradt leveleket automatikusan, időrendben pótolja (alapból 30 napra visszamenőleg, `gmail.lookback_days`).

(Alternatíva: [NSSM](https://nssm.cc/) segítségével valódi Windows szolgáltatásként is futtatható.)

## 7/B. Kezelőfelület (0.6.0-tól)

Megnyitás: asztali **Rendelésrögzítő** ikon, vagy Start menü > Rendelésrögzítő (0.6.6-tól saját ablakban,
böngésző nélkül; RendelesAgentUI.exe). Bejelentkezéskor egy ikon jelenik meg az óra mellett: kattintásra
megnyílik az ablak, jobb gombbal Szünet / Folytatás / Ellenőrzés most / Kilépés. Az ablak bezárása csak
elrejti; a rögzítés a háttérben mindig tovább fut. 0.6.20-tól a háttérben futó rögzítő ablak nélküli
(RendelesAgentHatter.exe, a Feladatütemező indítja), így nincs véletlenül bezárható fekete ablak; egyszerre
csak egy példány futhat. A konzolos RendelesAgent.exe a --check / --nevteszt / --atiras parancsokhoz maradt. A felület adatai a
http://localhost:8765 címről jönnek (csak ezen a gépen érhető el). A saját ablakhoz a Windowsba épített
Microsoft Edge WebView2 kell; ha hiányzik, a böngészőben nyílik meg.

Mit mutat:
- **Most**: melyik hívás feldolgozása tart, melyik lépésnél (letöltés, átírás %-kal, MI kinyerés,
  2. ellenőrzés, táblázatba írás), hány hívás vár sorban, mikor lesz a következő Gmail-ellenőrzés.
- **Claude felhasználás**: az előfizetés 5 órás munkamenet- és heti limitje (ugyanaz, mint a Claude
  Code `/usage` parancsában), elhasznált tokenek, becsült költség dollárban és forintban. Előfizetéssel
  ez nem kerül külön pénzbe: azt mutatja, mennyi lenne API-kulccsal.
- **Összesítés** (ma / 7 nap / 30 nap / összes): meghallgatott hívások, Kérte / Elutasítja /
  Bizonytalan / Egyeztetni, Ellenőrizendő, hibák, átlagos feldolgozási idő, óránkénti kapacitás.
- **Hívások** listája szűrővel és kereséssel; egy sorra kattintva: döntő kérdés és válasz, kinyert adatok,
  a hangfelvétel lejátszója és az átirat (az időpontra kattintva oda ugrik a felvételben).
- Gombok: **Szünet / Folytatás**, **Ellenőrzés most**, hibás hívásnál **Újrapróbálás**.
- **Rendszer**: GPU/CPU, modellek, a Gmail-engedély lejárata (tesztüzemben 7 naponként), tárhely.

**Rendelések fül** (0.6.5-től): minden ügyfél egy kártyán a táblázat összes adatával (státusz, név, telefon,
cím, termék, ár, döntő válasz, ellenőrizendő), szűrés napra és státuszra, kereső, másolás gombok, letöltés
Excelben megnyitható fájlba, statisztikák (rendelések értéke, átlag, top termékek) és ügyfél-előzmény
(azonos telefonszám alapján: hányszor hívták, mit rendelt). 0.6.7-től a lista közvetlenül a Google táblázatból jön (percenként frissül, + „Frissítés a táblázatból” gomb), így a
kézzel beírt vagy javított sorok is látszanak; a helyi adatok (döntő válasz, hangfelvétel) a Gmail
üzenetazonosító alapján kapcsolódnak hozzá. Claude-ot nem használ.

**0.6.9-től** új, letisztultabb kinézet (bal oldali menü: Áttekintés, Rendelések, Vásárlók). A Rendelések
fül táblázatos lista napokra bontva; egy sorra kattintva jobb oldalt nyílik meg minden adat.

**Vásárlók fül** (0.6.9-től): ügyfelenként összesítve (azonos telefonszám, vagy név + irányítószám):
hányszor hívták, hányszor rendelt, összesen mennyiért, mit rendelt, első/utolsó hívás, utolsó státusz.
Fent: ügyfelek és vásárlók száma, többször rendelők, összes érték, átlag vásárlónként, legjobb vásárlók,
hányszor rendeltek, települések. Szűrés (rendelt, többször rendelt, többször hívott, függő döntés, nem
rendelt), rendezés az oszlopfejlécre kattintva, kereső, letöltés Excelbe. Szintén a táblázatból számol.

**Adatok javítása** (0.6.21-től): egy rendelést megnyitva az „Adatok javítása” gombbal a név, cím,
irányítószám, település, telefon, e-mail, termék, ár, státusz és megjegyzés átírható. Mentéskor a program
a Google-táblázat ugyanazon sorába írja (a Gmail-azonosító alapján keresi meg, így a sorrend változása nem
gond), és a sor „adat módosítva” jelölést kap. Minden javítás bekerül a `data\javitasok.jsonl` naplóba
(régi → új érték, a hozzá tartozó átiratrészlet); ebből tanul a program a következő hívásoknál.
Csak akkor működik, ha az agent fut.

**Kijavítva jelölő**: a javító űrlap alján „Kijavítva?” jelölőnégyzet van. Bepipálva és mentve eltűnik a rendelésről
a „pontosítani” figyelmeztetés, a sor zöld lesz a felületen, és a Google-táblázatban is halványzöldre színeződik
(a sárga „ellenőrizendő” háttér helyett). Ha minden adat jó, javítás nélkül is lezárható az „Ellenőriztem, rendben
van” gombbal. A jelölés visszavonható (a sor újra sárga lesz). A jelölések a `data\kijavitva.json` fájlban vannak.
A Rendelések nézetben „Kijavítva” szűrő, a „Mentés és következő” / „Következő pontosítandó” gombokkal pedig sorban
végig lehet menni a pontosítandó rendeléseken. Az ügyfél a linken át ugyanígy jelölhet, ha javíthat.

**Ugrás a hanganyagba**: az „Adat, amit érdemes pontosítani” tételek mellett ▶ m:ss gomb van, ami a
felvételt arra a pontra tekeri, ahol az adott rész elhangzik (mint a döntő válasznál).

**Claude-belépés figyelmeztetés**: ha a Claude nincs bejelentkezve (vagy lejárt), a felület tetején piros
sáv jelenik meg „Bejelentkezés a Claude-ba” gombbal.

**Kiértékelés fül** (0.6.22-től): napi / heti / havi bontásban a hívások elemzése a hívásmenet (script)
fejlesztéséhez: konverzió levéltípus, termék, ár, napszak és hívás hossza szerint; leggyakoribb kifogások
(idézetekkel, ▶ ugrással a felvételbe), megválaszolatlan kérdések, hol esnek ki az ügyfelek, kiegészítő ajánlat
hatása, döntés okai, hangulat, megmenthető (visszahívandó) ügyfelek, jó és tanulságos példák. Ezeket a program
hívásonként a kinyerés során címkézi (kb. +10–15% token), az összesítés tokenek nélkül készül. Az írásos
elemzést (javasolt válaszok, javítási javaslatok) naponta egyszer, 22 óra után egy Claude-hívás írja meg; ha a
Claude 5 órás kerete 80% fölött van, kihagyja és később próbálja. Gombbal is kérhető. Beállítás: `evaluation:`.

**Ügyfél javíthat a linken át** (0.6.23-tól): `dashboard.remote.allow_edit: true` mellett a belépett ügyfél
is látja az „Adatok javítása” gombot. A javítás ugyanúgy a táblázatba és a tanulási naplóba kerül, „ügyfél
javította” jelöléssel. Szüneteltetni, elemzést indítani, beállítást módosítani a linken át továbbra sem lehet.

**Élő nézet ügyfélnek** (előkészítve, alapból kikapcsolva): `dashboard.remote.enabled: true` mellett a
felület kívülről csak felhasználónévvel és jelszóval nyílik meg, és ott csak megtekinthető (nincs
Szünet/Ellenőrzés/Újrapróbálás, nincs napló). Az internetes elérés (alagút) még nincs beállítva.

Beállítások a config.yaml `dashboard:` részében (port, árfolyam). Ha az agent nem fut, az ikon a korábbi
adatokat akkor is megmutatja (csak megtekintés).

## 8. Napi működés, hibák

- `logs\agent.log` – minden esemény; `logs\hibak.log` – csak a hibák.
- Egy levelet legfeljebb 3-szor próbál újra (`runtime.max_attempts`); utána `Rendelés-HIBA` címkét kap a Gmailben, ezeket kézzel kell rögzíteni.
- A táblázatban az **„Ellenőrizendő”** oszlopba írja a Claude, ha valamit bizonytalanul hallott (pl. házszám). Az **„Átirat”** oszlopban visszaolvasható a teljes beszélgetés.
- Újrafeldolgozás: töröld a `data\state.sqlite` fájlt (ekkor a `query`-ben megadott időszak minden levelét újra beírja!).

## Telepítő készítése (fejlesztőnek)

- Automatikusan: a `.github/workflows/build-windows.yml` GitHubon minden módosítás után elkészíti a telepítőt (Actions → Artifacts).
- Kézzel, Windowson: Python 3.12 + Inno Setup 6 telepítése után `packaging\build_windows.bat`. Eredmény: `dist\installer\`.
- Új verzió: írd át a `VERSION` fájlt (pl. `0.2.0-beta`).

## Mappa felépítése

```
rendeles-agent\
  agent\               a program
  tests\               minta átirat és minta e-mail a teszt módhoz
  config.example.yaml  beállítások mintája (másold config.yaml-ra)
  secrets\             kulcsfájlok (NE oszd meg)
  data\                letöltött hangok, állapot, CSV
  logs\                naplók
  start_agent.bat      indítás (Feladatütemezőnek)
  teszt.bat            teszt mód
```

## NVIDIA videókártya (GPU) használata

A `config.yaml`-ban `transcription.device: auto` mellett a program magától a videókártyát használja, ha talál
NVIDIA kártyát és a CUDA könyvtárakat. Ezeket (cuBLAS és cuDNN, CUDA 12) a `C:\RendelesAgent\cuda` mappába kell
tenni (a `*.dll` fájlokat). Ha hiányoznak, a program magától CPU-n fut tovább; a naplóban az
"Átirat kész (cuda)" vagy "(cpu)" sor mutatja, melyiken fut.

## Utcalista (OpenStreetMap)

A címjavításhoz a program a magyar közterületnevek településenkénti listáját használja
(`agent/data/utcak.json.gz`, Budapesten kerületenként). Forrás: OpenStreetMap, az Overture Maps
2026-11-18-i kiadásán keresztül. © OpenStreetMap-közreműködők, ODbL 1.0 –
https://www.openstreetmap.org/copyright

## Claude bejelentkezés

`RendelesAgent.exe --claude-belepes` ellenőrzi, hogy a Claude Code telepítve és bejelentkezve van-e,
és ha nem, megnyitja a bejelentkezést (szükség esetén előbb telepíti a Claude Code-ot). Ha a Claude
nem érhető el (nincs belépve, elfogyott a keret), a program NEM ír be csak a levélből kitöltött sort,
hanem 5 percenként újrapróbálja; a levelek addig várnak (`extraction.email_only_when_unavailable: true`
visszaállítja a régi viselkedést).
