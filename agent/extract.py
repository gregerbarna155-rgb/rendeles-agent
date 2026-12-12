"""Rendelési adatok kinyerése az átiratból a Claude API-val (strukturált JSON kimenet)."""
import json
import logging

log = logging.getLogger(__name__)

SYSTEM = (
    "Telefonos értékesítési hívások magyar nyelvű, gépi átiratából rendelési adatokat nyersz ki. "
    "Az átirat beszédfelismerésből származik, lehetnek benne félrehallások: a betűzött neveket, "
    "számokat, irányítószámokat rakd össze helyesen. Csak azt írd be, ami a beszélgetésben elhangzott; "
    "amit nem tudsz, hagyd üresen (ne találj ki adatot). Ha valami bizonytalan, írd le a "
    "'bizonytalan' mezőben röviden. Az e-mail tárgya a kampány adatait tartalmazza (termék, "
    "ártartomány, ajánlott ár, kimenetel): ezt használd támpontnak, de a beszélgetésben "
    "elhangzott tényleges rendelés (darabszám, ár) az irányadó. A beszédfelismerő a ritka "
    "vezetékneveket és településneveket gyakran elrontja: a települést az irányítószám alapján "
    "javítsd a valódi magyar településnévre (pl. '9090 panel halló' -> Pannonhalma). A nevet a "
    "legvalószínűbb magyar írásmóddal add meg, és ha nem egyértelmű, írd a 'bizonytalan' mezőbe. "
    "Ha az ügyfél egy kiegészítő ajánlatot (pl. második darab) elutasít, a rendelés az előzőleg "
    "elfogadott tételre szól. Az <email_szoveg> a hívórendszer (VCC) saját, gyakran pontatlan "
    "feljegyzése (Név, Cím, Telefonszáma, Értékesítési ár): használd támpontnak és a hangfelvétellel "
    "összevetve add meg a helyes, rendezett adatot (pl. 'első emelet kettő' -> '1/2'). A telefonszámot "
    "innen vedd. Ha a hívás végén a kiszállítás vagy a rendelés még egyeztetésre szorul (pl. "
    "kolléga visszahívja), a státusz 'Egyeztetni', és a megjegyzésbe írd az okát."
)


def build_schema(fields: list) -> dict:
    props = {f["key"]: {"type": "string", "description": f.get("description", f.get("label", ""))}
             for f in fields}
    props["bizonytalan"] = {"type": "string",
                            "description": "Bizonytalan vagy ellenőrizendő adatok rövid felsorolása, magyarul"}
    props["van_rendeles"] = {"type": "boolean",
                             "description": "Igaz, ha a hívásban ténylegesen rendelés történt"}
    return {"type": "object", "properties": props,
            "required": list(props.keys()), "additionalProperties": False}


class Extractor:
    def __init__(self, cfg: dict):
        import anthropic  # ANTHROPIC_API_KEY környezeti változóból olvassa
        self.client = anthropic.Anthropic()
        self.cfg = cfg
        self.schema = build_schema(cfg["fields"])

    def extract(self, transcript: str, email_text: str = "", subject: str = "") -> dict:
        user = f"<atirat>\n{transcript}\n</atirat>"
        if subject:
            user += f"\n\n<email_targy>\n{subject}\n</email_targy>"
        if email_text.strip():
            user += f"\n\n<email_szoveg>\n{email_text[:4000]}\n</email_szoveg>"
        resp = self.client.messages.create(
            model=self.cfg.get("model", "claude-haiku-5-5"),
            max_tokens=self.cfg.get("max_tokens", 16000),
            system=SYSTEM,
            output_config={"format": {"type": "json_schema", "schema": self.schema}},
            messages=[{"role": "user", "content": user}],
        )
        u = resp.usage
        log.info("Claude tokenek: bemenet %s, kimenet %s", u.input_tokens, u.output_tokens)
        if resp.stop_reason == "refusal":
            raise RuntimeError("A Claude elutasította a kérést (refusal)")
        if resp.stop_reason == "max_tokens":
            raise RuntimeError("A válasz levágódott (max_tokens), növeld az extraction.max_tokens értékét")
        text = next((b.text for b in resp.content if b.type == "text"), None)
        if not text:
            raise RuntimeError("A Claude nem adott vissza strukturált választ")
        return json.loads(text)


class FakeExtractor:
    """Teszt módhoz, ha nincs API kulcs: egyszerű, kulcsszavas kitöltés."""
    def __init__(self, cfg):
        self.cfg = cfg

    def extract(self, transcript: str, email_text: str = "", subject: str = "") -> dict:
        out = {f["key"]: "" for f in self.cfg["fields"]}
        out.update(megjegyzes="(KAMU kinyerés, teszt mód API kulcs nélkül)",
                   bizonytalan="teszt", van_rendeles=True)
        return out
