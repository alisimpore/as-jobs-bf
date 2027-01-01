#!/usr/bin/env python3
"""Met à jour offres.json avec les offres récentes d'emploisburkina.bf.

- Les offres ajoutées à la main (sans "auto": true) ne sont jamais modifiées.
- Les offres collectées sont marquées "auto": true et retirées une fois expirées.
- Le script respecte le robots.txt du site et ne lit qu'un nombre limité de pages par passage.
"""
import json
import re
import sys
import time
import datetime as dt
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from html.parser import HTMLParser

BASE = "https://emploisburkina.bf"
SOURCE = "emploisburkina.bf"
UA = "AS-Jobs-BF/1.0 (+https://as-jobs.netlify.app; as.jobsbf@gmail.com)"
FICHIER = "offres.json"
MAX_PAGES = 20          # pages d'offres lues par passage
PAUSE = 2.5             # secondes entre deux requêtes
DELAI = 12              # secondes d'attente maximale par page
ECHECS_MAX = 4          # arrêt après autant d'échecs de suite (site lent ou qui bloque)
IGNORES_MAX = 600       # nombre d'adresses déjà vues gardées en mémoire
AGE_MAX_SANS_DATE = 45  # jours
GARDER_EXPIREES = 30    # jours (offres manuelles expirées)

MOIS = {"janvier": 1, "février": 2, "fevrier": 2, "mars": 3, "avril": 4, "mai": 5, "juin": 6,
        "juillet": 7, "août": 8, "aout": 8, "septembre": 9, "octobre": 10, "novembre": 11,
        "décembre": 12, "decembre": 12}
VILLES = ["Ouagadougou", "Bobo-Dioulasso", "Koudougou", "Ouahigouya", "Banfora", "Kaya", "Tenkodogo",
          "Fada N'Gourma", "Dédougou", "Dori", "Gaoua", "Ziniaré", "Réo", "Manga", "Pouytenga", "Djibo",
          "Télétravail"]
CONTRATS = {"cdi": "CDI", "cdd": "CDD", "stage": "Stage", "intérim": "Intérim", "interim": "Intérim",
            "consultation": "Consultation", "consultance": "Consultation"}
SECTEURS = [
    (r"informatique|data|développ|digital|télécom", "Informatique & Data"),
    (r"communication", "Communication"),
    (r"marketing|commercial|vente", "Marketing & Vente"),
    (r"assurance", "Assurance"),
    (r"banque|finance|microfinance", "Banque & Finance"),
    (r"compta|audit", "Comptabilité & Audit"),
    (r"ressources humaines|\brh\b", "Ressources Humaines"),
    (r"santé|médic|pharma|infirm", "Santé & Pharmacie"),
    (r"btp|génie civil|construction|immobilier|architect", "BTP & Immobilier"),
    (r"agri|élevage|agro", "Agriculture & Élevage"),
    (r"transport|logistique|chauffeur|livraison", "Logistique & Transport"),
    (r"énergie|électri", "Énergie"),
    (r"mine|minier|industrie|maintenance|mécanic", "Mines & Industrie"),
    (r"hôtel|restaura|tourisme|cuisin", "Hôtellerie, Tourisme & Restauration"),
    (r"\bong\b|humanitaire|social|développement durable", "ONG & Social"),
    (r"juridique|droit|juriste", "Droit & Juridique"),
    (r"éducation|enseign|formation", "Éducation"),
    (r"secrétaire|secrétariat|assistant", "Secrétariat"),
    (r"sécurité|gardien", "Sécurité & Gardiennage"),
    (r"statistique", "Statistique"),
    (r"administration|gestion|direction|management", "Administration & Gestion"),
]


def aujourdhui():
    return dt.date.today()


def log(*a):
    print(*a, flush=True)


# ------------------------------------------------------------------ réseau
_robots = None


def autorise(url):
    global _robots
    if _robots is None:
        _robots = urllib.robotparser.RobotFileParser()
        try:
            req = urllib.request.Request(BASE + "/robots.txt", headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=DELAI) as r:
                _robots.parse(r.read().decode("utf-8", "replace").splitlines())
        except Exception:
            _robots.parse([])  # pas de robots.txt lisible : on autorise
    return _robots.can_fetch(UA, url)


def telecharge(url):
    if not autorise(url):
        log("  refusé par robots.txt :", url)
        return None
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "fr"})
        with urllib.request.urlopen(req, timeout=DELAI) as r:
            return r.read().decode("utf-8", "replace")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        log("  échec :", url, e)
        return None
    finally:
        time.sleep(PAUSE)


# ------------------------------------------------------------------ analyse HTML
class Page(HTMLParser):
    BLOCS = {"p", "div", "br", "li", "ul", "ol", "tr", "td", "th", "h1", "h2", "h3", "h4", "h5", "h6",
             "section", "article", "header", "footer", "main", "table", "dt", "dd", "label"}
    IGNORE = {"script", "style", "noscript", "svg"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.txt = []
        self.meta = {}
        self.titre_doc = ""
        self.h1 = ""
        self._ignore = 0
        self._in_title = False
        self._in_h1 = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in self.IGNORE:
            self._ignore += 1
        if tag == "meta":
            cle = a.get("property") or a.get("name")
            if cle and a.get("content"):
                self.meta[cle.lower()] = a["content"].strip()
        if tag == "title":
            self._in_title = True
        if tag == "h1":
            self._in_h1 = True
        if tag in self.BLOCS:
            self.txt.append("\n")

    def handle_endtag(self, tag):
        if tag in self.IGNORE and self._ignore:
            self._ignore -= 1
        if tag == "title":
            self._in_title = False
        if tag == "h1":
            self._in_h1 = False
        if tag in self.BLOCS:
            self.txt.append("\n")

    def handle_data(self, data):
        if self._ignore:
            return
        if self._in_title:
            self.titre_doc += data
        if self._in_h1:
            self.h1 += data
        self.txt.append(data)

    def lignes(self):
        brut = "".join(self.txt).replace("\xa0", " ")
        out = []
        for l in brut.split("\n"):
            l = re.sub(r"\s+", " ", l).strip()
            if l:
                out.append(l)
        return out


def mois_num(mot):
    mot = mot.lower().rstrip(".")
    if mot in MOIS:
        return MOIS[mot]
    if len(mot) >= 3:
        for nom, num in MOIS.items():
            if nom.startswith(mot):
                return num
    return None


def date_fr(s):
    s = s.lower()
    m = re.search(r"(\d{1,2})(?:er)?\s+([a-zéèêûôîàç]+)\.?\s+(\d{4})", s)
    if m and mois_num(m.group(2)):
        try:
            return dt.date(int(m.group(3)), mois_num(m.group(2)), int(m.group(1)))
        except ValueError:
            return None
    m = re.search(r"(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{4})", s)
    if m:
        try:
            return dt.date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        except ValueError:
            return None
    return None


def secteur_depuis(texte):
    t = texte.lower()
    for motif, nom in SECTEURS:
        if re.search(motif, t):
            return nom
    return "Autres secteurs"


def analyse_offre(html_src, url):
    p = Page()
    p.feed(html_src)
    lignes = p.lignes()
    texte = "\n".join(lignes)

    brut = p.meta.get("og:title") or p.h1.strip() or p.titre_doc.strip()
    brut = re.sub(r"\s*[|\-–]\s*(emplois?\s*burkina.*)$", "", brut, flags=re.I).strip()
    if not brut:
        return None
    m = re.match(r"^(.*?)\s+recrute(?:nt)?\s+(?:un\(e\)|une|un|des|deux|trois|quatre|cinq|\d+)?\s*(.+)$", brut, re.I)
    if m and len(m.group(1)) > 1:
        societe, titre = m.group(1).strip(), m.group(2).strip()
    else:
        societe, titre = "", brut
        m2 = re.search(r"(?:Entreprise|Société|Employeur)\s*:?\s*([^\n|]{2,60})", texte)
        if m2:
            societe = m2.group(1).strip()
    titre = titre[:1].upper() + titre[1:]
    societe = societe or "Non précisé"

    limite = None
    m = re.search(r"date\s+limite[^0-9\n]{0,40}?((?:\d{1,2}(?:er)?\s+[a-zéèêûôîàç]+\.?\s+\d{4})|(?:\d{1,2}[/\-.]\d{1,2}[/\-.]\d{4}))", texte, re.I)
    if m:
        limite = date_fr(m.group(1))

    contrat = "Non précisé"
    m = re.search(r"Contrat\s*:?\s*([^\n]{2,45})", texte)
    zone = (m.group(1) if m else "") + " " + brut + " " + texte[:1800]
    for motif, nom in [(r"indétermin", "CDI"), (r"\bcdi\b", "CDI"), (r"détermin", "CDD"), (r"\bcdd\b", "CDD"),
                       (r"\bstage", "Stage"), (r"int[ée]rim", "Intérim"), (r"consultan|consultation", "Consultation"),
                       (r"temps partiel", "Temps partiel"), (r"temps plein", "Temps plein")]:
        if re.search(motif, zone, re.I):
            contrat = nom
            break

    ville = "Burkina Faso"
    m = re.search(r"(?:Lieu de travail|Lieu|Ville|Localisation)\s*:?\s*([^\n,;|]{2,40})", texte)
    cible = m.group(1) if m else ""
    for v in VILLES:
        if v.lower() in (cible or texte[:2500]).lower():
            ville = v
            break

    domaine = ""
    m = re.search(r"(?:Domaine|Secteur|Catégorie)\s*:?\s*([^\n|]{3,60})", texte)
    if m and ":" not in m.group(1):
        domaine = m.group(1)
    for k, l in enumerate(lignes[:60]):
        if re.match(r"^Niveau\b", l) and k + 1 < len(lignes) and len(lignes[k + 1]) < 60 and "burkina" not in lignes[k + 1].lower():
            domaine = domaine or lignes[k + 1]
            break
    secteur = secteur_depuis(domaine + " " + titre)

    desc = p.meta.get("og:description") or p.meta.get("description") or ""
    if not desc:
        longues = [l for l in lignes if len(l) > 90]
        desc = longues[0] if longues else ""
    desc = re.sub(r"\s+", " ", desc).strip()
    if len(desc) > 280:
        desc = desc[:277].rsplit(" ", 1)[0] + "…"

    return {"title": titre, "company": societe, "ville": ville, "secteur": secteur, "contrat": contrat,
            "deadline": limite.isoformat() if limite else "", "desc": desc or titre, "url": url}


# ------------------------------------------------------------------ découverte
def ids_offres():
    trouves = set()
    accueil = telecharge(BASE + "/")
    if accueil is None:
        return None
    trouves.update(int(i) for i in re.findall(r"/post/(\d+)", accueil))
    plan = telecharge(BASE + "/sitemap.xml")
    if plan:
        enfants = re.findall(r"<loc>\s*([^<\s]+\.xml[^<\s]*)\s*</loc>", plan)
        trouves.update(int(i) for i in re.findall(r"/post/(\d+)", plan))
        for e in enfants[:3]:
            sous = telecharge(e)
            if sous:
                trouves.update(int(i) for i in re.findall(r"/post/(\d+)", sous))
    return sorted(trouves, reverse=True)


# ------------------------------------------------------------------ fusion
def est_vraie_offre(o):
    t = (o.get("title") or "").lower()
    if not t or t.startswith("emplois burkina") or "offres d'emploi" in t or "offres d’emploi" in t:
        return False
    if (o.get("company") or "").lower() in ("toutes les entreprises",):
        return False
    return True


def cle_doublon(o):
    t = re.sub(r"[^a-z0-9]+", " ", (o.get("title") or "").lower()).strip()
    c = re.sub(r"[^a-z0-9]+", " ", (o.get("company") or "").lower()).split()
    return t + "|" + (c[0] if c else "")


def sans_doublons(liste):
    vus, out, rejetees = set(), [], []
    for o in liste:
        k = cle_doublon(o)
        if k in vus:
            rejetees.append(o.get("url", ""))
            continue
        vus.add(k)
        out.append(o)
    return out, rejetees


def active(o, auj):
    try:
        if o.get("deadline"):
            return dt.date.fromisoformat(o["deadline"]) >= auj
        ajout = dt.date.fromisoformat(o.get("added", ""))
        return (auj - ajout).days <= AGE_MAX_SANS_DATE
    except ValueError:
        return True


def garder_manuelle(o, auj):
    try:
        if o.get("deadline"):
            return (auj - dt.date.fromisoformat(o["deadline"])).days <= GARDER_EXPIREES
    except ValueError:
        pass
    return True


def main():
    auj = aujourdhui()
    try:
        with open(FICHIER, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {"updated": "", "offres": []}
    offres = data.get("offres", [])

    manuelles = [o for o in offres if not o.get("auto") and garder_manuelle(o, auj)]
    anciennes = [o for o in offres if o.get("auto") and active(o, auj) and est_vraie_offre(o)]
    ignores = list(data.get("ignores", []))
    connues = {o["url"] for o in offres if o.get("url")} | set(ignores)

    ids = ids_offres()
    nouvelles = []
    if ids is None:
        log("Site injoignable : aucune nouvelle offre lue, offres existantes conservées.")
    else:
        candidats = [i for i in ids if f"{BASE}/post/{i}" not in connues][:MAX_PAGES]
        log(f"{len(ids)} offres repérées, {len(candidats)} nouvelles à lire.")
        echecs = 0
        for i in candidats:
            url = f"{BASE}/post/{i}"
            src = telecharge(url)
            if not src:
                echecs += 1
                if echecs >= ECHECS_MAX:
                    log("Trop d'échecs de suite : arrêt, reprise au prochain passage.")
                    break
                continue
            echecs = 0
            try:
                o = analyse_offre(src, url)
            except Exception as e:  # une page étrange ne doit pas tout arrêter
                log("  page ignorée :", url, e)
                ignores.append(url)
                continue
            if not o or not est_vraie_offre(o):
                ignores.append(url)
                continue
            if o["deadline"] and dt.date.fromisoformat(o["deadline"]) < auj:
                ignores.append(url)
                continue
            o.update({"added": auj.isoformat(), "source": SOURCE, "auto": True})
            nouvelles.append(o)
            log("  +", o["title"], "|", o["company"], "|", o["ville"], "|", o["contrat"], "|", o["deadline"] or "sans date")

    automatiques, doublons = sans_doublons(nouvelles + anciennes)
    ignores += [u for u in doublons if u and u not in ignores]
    resultat = automatiques + manuelles
    ignores = ignores[-IGNORES_MAX:]
    apres = json.dumps([resultat, ignores], ensure_ascii=False, sort_keys=True)
    avant = json.dumps([offres, list(data.get("ignores", []))], ensure_ascii=False, sort_keys=True)
    if apres == avant:
        log("Aucun changement.")
        return 0
    data["offres"] = resultat
    data["ignores"] = ignores
    data["updated"] = auj.isoformat()
    with open(FICHIER, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    log(f"offres.json mis à jour : {len(automatiques)} offre(s) collectée(s), {len(resultat)} au total.")
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 1:  # pour les essais : python collect.py http://localhost:8790
        BASE = sys.argv[1].rstrip("/")
        PAUSE = 0
    sys.exit(main())
