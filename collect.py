#!/usr/bin/env python3
"""Met à jour offres.json avec les offres récentes de plusieurs sites d'emploi du Burkina Faso.

Sources : emploisburkina.bf, humanitairehub.com, criburkina.com, ici-pe.com.
(bfemploi.com n'est pas lu : le site affiche une page de contrôle « Un instant, s'il vous plaît… » aux robots.)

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
# Chaque source : où lire la liste des offres, comment reconnaître un lien d'offre, et comment filtrer.
#   filtre_liste : ne garde que les cartes de la liste qui parlent du Burkina (sites internationaux)
#   filtre_page  : vérifie sur la page de l'offre qu'une ville du Burkina est citée
SOURCES = [
    {"nom": "humanitairehub.com", "base": "https://humanitairehub.com",
     "listes": ["/offres-emploi/", "/offres-emploi/?pg=2", "/offres-emploi/?pg=3", "/offres-emploi/?pg=4",
                "/offres-emploi/?pg=5", "/offres-emploi/?pg=6", "/offres-emploi/?pg=7"],
     "lien": r"/emploi/[^/\"'\s?#]+/", "filtre_liste": True, "filtre_page": False, "societe": "", "societe_liste": True, "contrat_page": False, "delai": 25,
     "site_re": r"humanitaire\s*hub"},
    {"nom": "criburkina.com", "base": "https://criburkina.com",
     "listes": ["/", "/?of=2", "/?of=3"], "lien": r"/offredetail/\d+",
     "filtre_liste": False, "filtre_page": False, "societe": "CRI Burkina (cabinet de recrutement)",
     "site_re": r"cri\s*burkina"},
    {"nom": "ici-pe.com", "base": "https://www.ici-pe.com",
     "listes": ["/jobs/", "/postes/", "/"], "lien": r"/poste/[^/\"'\s?#]+/",
     "filtre_liste": False, "filtre_page": True, "societe": "ICI Partenaire Entreprises (cabinet de recrutement)",
     "site_re": r"ici[\s\-]*(?:pe|partenaire)"},
]
ACTIVES = {"emploisburkina.bf"} | {c["nom"] for c in SOURCES}
VERSION_COLLECTE = 6
MAX_PAR_SOURCE = 10     # pages d'offres lues par source et par passage
BURKINA_RE = re.compile(r"burkina|ouagadougou|bobo|koudougou|ouahigouya|banfora|fada|dédougou|dedougou|tenkodogo|kaya\b|gaoua|ziniar", re.I)
UA = "AS-Jobs-BF/1.0 (+https://as-jobs.netlify.app; as.jobsbf@gmail.com)"
FICHIER = "offres.json"
MAX_PAGES = 20          # pages d'offres lues par passage
PAUSE = 2.5             # secondes entre deux requêtes
DELAI = 12              # secondes d'attente maximale par page
ECHECS_MAX = 4          # arrêt après autant d'échecs de suite (site lent ou qui bloque)
IGNORES_MAX = 1500       # nombre d'adresses déjà vues gardées en mémoire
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
_robots = {}


def autorise(url):
    u = urllib.parse.urlsplit(url)
    hote = u.scheme + "://" + u.netloc
    if hote not in _robots:
        rp = urllib.robotparser.RobotFileParser()
        try:
            req = urllib.request.Request(hote + "/robots.txt", headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=DELAI) as r:
                rp.parse(r.read().decode("utf-8", "replace").splitlines())
        except Exception:
            rp.parse([])  # pas de robots.txt lisible : on autorise
        _robots[hote] = rp
    return _robots[hote].can_fetch(UA, url)


def telecharge(url, delai=DELAI):
    if not autorise(url):
        log("  refusé par robots.txt :", url)
        return None
    try:
        for essai in (1, 2):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "fr"})
                with urllib.request.urlopen(req, timeout=delai) as r:
                    return r.read().decode("utf-8", "replace")
            except (TimeoutError, urllib.error.URLError) as e:
                if essai == 2 or not isinstance(getattr(e, "reason", e), TimeoutError) and "timed out" not in str(e):
                    raise
        return None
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
        self.titres = []
        self._tete = None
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
        if tag in ("h2", "h3", "h4"):
            self._tete = []
        if tag in self.BLOCS:
            self.txt.append("\n")

    def handle_endtag(self, tag):
        if tag in self.IGNORE and self._ignore:
            self._ignore -= 1
        if tag == "title":
            self._in_title = False
        if tag == "h1":
            self._in_h1 = False
        if tag in ("h2", "h3", "h4") and self._tete is not None:
            t = re.sub(r"\s+", " ", "".join(self._tete)).strip()
            if t:
                self.titres.append(t)
            self._tete = None
        if tag in self.BLOCS:
            self.txt.append("\n")

    def handle_data(self, data):
        if self._ignore:
            return
        if self._in_title:
            self.titre_doc += data
        if self._in_h1:
            self.h1 += data
        if self._tete is not None:
            self._tete.append(data)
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


def analyse_offre(html_src, url, cfg=None):
    cfg = cfg or {}
    p = Page()
    p.feed(html_src)
    lignes = p.lignes()
    texte = "\n".join(lignes)

    brut = p.meta.get("og:title") or p.h1.strip() or p.titre_doc.strip()
    site_re = cfg.get("site_re")
    if site_re and re.fullmatch(r"\W*(?:" + site_re + r")\W*", brut or "", re.I):  # titre de page = nom du site
        generique = r"\W*(?:description|détails?|profil|missions?|présentation|contact|postuler|offres?|menu|accueil|résumé|informations?|critères|conditions|compétences|avantages|à propos|partager|recherche|filtres?|" + site_re + r")\W*"
        brut = p.h1.strip()
        if not brut or re.fullmatch(r"\W*(?:" + site_re + r")\W*", brut, re.I):
            brut = next((t for t in p.titres if not re.fullmatch(generique, t, re.I) and 4 < len(t) < 160), "") or cfg.get("ancre", "")
    brut = re.sub(r"\s*[-–]\s*Offre d.emploi\b.*$", "", brut, flags=re.I).strip()
    brut = re.sub(r"\s*[|\-–]\s*(emplois?\s*burkina.*)$", "", brut, flags=re.I).strip()
    if cfg.get("site_re"):  # retire le nom du site à la fin du titre
        brut = re.sub(r"\s*[|\-–—:]\s*[^|\-–—:]{0,40}" + cfg["site_re"] + r".*$", "", brut, flags=re.I).strip()
    if not brut:
        return None
    if re.match(r"^\s*(?:\d+\s+)?offres?\s+d.emploi", brut, re.I) or re.fullmatch(r"\W*(?:plusieurs\s+)?postes?\W*|\W*(?:en savoir plus|voir l.offre|postuler)\W*", brut, re.I):
        return None
    tete = "\n".join(lignes[:80]).lower()
    if re.search(r"offre\s+(?:clôturée|cloturée|expirée|fermée|terminée)|poste\s+pourvu|candidatures?\s+(?:sont\s+)?(?:actuellement\s+)?(?:closes|clôturées|fermées)|\bclôturé\b", tete):
        return None
    m = re.match(r"^(.*?)\s+recrute(?:nt)?\s+(?:un\(e\)|une|un|des|deux|trois|quatre|cinq|\d+)?\s*(.+)$", brut, re.I)
    if m and len(m.group(1)) > 1:
        societe, titre = m.group(1).strip(), m.group(2).strip()
    else:
        societe, titre = "", brut
        m2 = re.search(r"(?<![A-Za-zéû])(?:Entreprise|Société|Employeur|Organisation|Organisme|Structure|Recruteur)\s*:\s*([^\n|]{2,60})", texte)
        if m2 and not re.match(r"^(?:recrut|recherch|:)", m2.group(1).strip(), re.I):
            societe = m2.group(1).strip()
    if re.search(r"partenaire entreprises", brut, re.I):  # titres du cabinet ICI-PE : « … (76) – Poste »
        m3 = re.search(r"^.*(?:\(\d{2,3}\)|[–—])\s*(?:un(?:e)?\s+)?(.{5,})$", brut)
        if m3:
            titre = m3.group(1).strip()
    if titre.isupper():  # titres tout en majuscules (ICI-PE) : « UN INGENIEUR D'AFFAIRE (H/F) »
        titre = re.sub(r"^(?:un|une)\s+", "", titre, flags=re.I).capitalize()
    if not societe and cfg.get("societe_liste") and cfg.get("carte"):
        carte = cfg["carte"]
        reste = ""
        bas = carte.lower()
        for repere in (titre, cfg.get("ancre") or ""):
            if not repere:
                continue
            i = bas.find(repere.lower())
            if i >= 0:
                reste = carte[i + len(repere):]
                break
            i = bas.find(repere[:25].lower())
            if i >= 0:
                reste = carte[i + 25:]
                break
        cut = re.search(BURKINA_RE.pattern + r"|\bJ-\d+", reste, re.I)
        cand = re.sub(r"[^\w)\].&'’]+$", "", (reste[:cut.start()] if cut else "").strip(" ,-·|"))
        cand = nettoie_societe(cand)
        if 2 <= len(cand) <= 60:
            societe = cand
    titre = titre[:1].upper() + titre[1:]
    societe = societe or cfg.get("societe") or "Non précisé"

    limite = None
    m = re.search(r"(?:date\s+limite|deadline|date\s+de\s+cl[ôo]ture|cl[ôo]ture|expire\s+le|avant\s+le|au\s+plus\s+tard\s+le|jusqu.au|dépôt\s+des\s+candidatures|limite\s+de\s+(?:réception|dépôt))[^0-9\n]{0,40}?((?:\d{1,2}(?:er)?\s+[a-zéèêûôîàç]+\.?\s+\d{4})|(?:\d{1,2}[/\-.]\d{1,2}[/\-.]\d{4}))", texte, re.I)
    if m:
        limite = date_fr(m.group(1))
    if not limite:
        m = re.search(r"candidatures?[^\n]{0,120}?(\d{1,2}(?:er)?\s+[a-zéèêûôîàç]+\.?\s+\d{4})", texte, re.I)
        if m:
            limite = date_fr(m.group(1))

    contrat = "Non précisé"
    m = re.search(r"Contrat\s*:?\s*([^\n]{2,45})", texte)
    zone = (m.group(1) if m else "") + " " + brut + " " + (cfg.get("carte", "")[:300] if cfg else "")
    cle_titre = re.sub(r"\W+", " ", titre.lower())[:25].strip()
    lignes_cle = [re.sub(r"\W+", " ", l.lower()) for l in lignes]
    debut = next((k for k, l in enumerate(lignes_cle) if cle_titre and cle_titre in l and len(lignes[k]) <= len(titre) + 4),
                 next((k for k, l in enumerate(lignes_cle) if cle_titre and cle_titre in l), 0))
    if cfg.get("contrat_page", True):  # le bloc « En bref » / les libellés sont en tête de page
        if cfg.get("nom"):  # sites avec menu : on ne regarde que l'en-tête de l'offre, sous le titre
            zone += " " + " ".join(lignes[debut: debut + 25])
        else:
            zone += " " + texte[:1800]
    for motif, nom in [(r"indétermin", "CDI"), (r"durée\s+déterminée|\bcdd\b", "CDD"), (r"\bcdi\b", "CDI"),
                       (r"\bstage", "Stage"), (r"contrat\s+d.int[ée]rim|mission\s+d.int[ée]rim|int[ée]rimaire", "Intérim"),
                       (r"consultan|consultation", "Consultation"),
                       (r"temps partiel", "Temps partiel"), (r"temps plein", "Temps plein")]:
        if re.search(motif, zone, re.I):
            contrat = nom
            break

    ville = "Burkina Faso"
    m = re.search(r"(?:Lieu de travail|Lieu|Ville|Localisation)\s*:?\s*([^\n,;|]{2,40})", texte)
    cible = m.group(1) if m else ""
    if cfg.get("nom"):  # sites avec menu : on ne regarde que l'en-tête de l'offre
        zone_ville = (cible or " ".join(lignes[debut: debut + 25])).lower().replace("-", " ")
    else:
        zone_ville = (cible or texte[:2500]).lower().replace("-", " ")
    for v in VILLES:
        if v.lower().replace("-", " ") in zone_ville:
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

    publiee = None
    m = re.search(r"(?:publi[ée]e?|post[ée]e?|mise?\s+en\s+ligne|date\s+de\s+publication|date\s+de\s+parution)(?:\s+(?:le|en\s+ligne\s+le))?[^0-9\n]{0,25}?((?:\d{1,2}(?:er)?\s+[a-zéèêûôîàç]+\.?\s+\d{4})|(?:\d{1,2}[/\-.]\d{1,2}[/\-.]\d{4}))", texte, re.I)
    if m:
        publiee = date_fr(m.group(1))
    if not publiee:
        m = re.search(r'(?:article:published_time|datePublished|datePosted)["\'\s:=content]+(\d{4})-(\d{2})-(\d{2})', html_src)
        if m:
            try:
                publiee = dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            except ValueError:
                publiee = None
    if publiee and publiee > dt.date.today():
        publiee = None

    o = {"title": titre, "company": societe, "ville": ville, "secteur": secteur, "contrat": contrat,
         "deadline": limite.isoformat() if limite else "", "desc": desc or titre, "url": url}
    if publiee:
        o["published"] = publiee.isoformat()
    if cfg.get("zone_pays"):  # le pays figure dans l'en-tête de l'offre, juste sous le titre
        o["_bf"] = bool(BURKINA_RE.search(" ".join(lignes[debut: debut + 15])))
    return o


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


def nettoie_societe(s):
    """Retire les étiquettes collées au nom (« Nouveau », 📍 lieu…)."""
    s = re.split(r"[📍⏰]", s or "")[0]
    s = re.sub(r"^(?:Nouveau|Nouvelle|Urgent)\s+", "", s.strip(), flags=re.I)
    return s.strip(" ,-·|")


def texte_brut(fragment):
    t = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", fragment, flags=re.S | re.I)
    t = re.sub(r"<[^>]+>", " ", t)
    return re.sub(r"\s+", " ", html_unescape(t)).strip()


def html_unescape(s):
    import html
    return html.unescape(s)


def liens_liste(cfg):
    """Adresses d'offres trouvées sur les pages de liste d'une source, avec le texte de leur carte."""
    base = cfg["base"]
    motif = re.compile(cfg["lien"])
    trouves, ordre = {}, []
    echecs = 0
    for chemin in cfg["listes"]:
        src = telecharge(urllib.parse.urljoin(base + "/", chemin.lstrip("/")), cfg.get("delai", DELAI))
        if not src:
            echecs += 1
            if echecs >= 2:  # le site ne répond pas : inutile d'insister
                break
            continue
        hrefs = [(m.start(), m.group(1), texte_brut(m.group(2)))
                 for m in re.finditer(r"<a\b[^>]*?href=[\"']([^\"']+)[\"'][^>]*>(.*?)</a>", src, re.S | re.I)]
        hrefs = [x for x in hrefs if motif.search(x[1])]
        log(f"  liste {chemin} : {len(src)} octets, {len(hrefs)} lien(s) d'offre")
        if not hrefs:  # secours : adresses d'offres présentes ailleurs que dans un lien (script, données)
            for m in re.finditer(r"[^\s\"'<>()]*?(?:" + cfg["lien"] + r")", src):
                hrefs.append((m.start(), m.group(0), None))
            if hrefs:
                log(f"    secours : {len(hrefs)} adresse(s) trouvée(s) dans le code de la page")
            else:
                exemples = [h for h in re.findall(r"href=[\"']([^\"']+)[\"']", src) if len(h) > 8][:6]
                log("    aucun lien reconnu ; exemples de liens de la page :", exemples)
        for k, (pos, h, ancre) in enumerate(hrefs):
            fin = hrefs[k + 1][0] if k + 1 < len(hrefs) else pos + 1500
            carte = "" if ancre is None else texte_brut(src[pos:min(fin, pos + 3000)])
            ancre = ancre or ""
            url = (base + h if h.startswith("/") and not h.startswith("//") else urllib.parse.urljoin(base + "/", h)).split("#")[0]
            if url not in trouves:
                trouves[url] = ["", ""]
                ordre.append(url)
            trouves[url][0] += " " + carte
            if len(ancre) > len(trouves[url][1]) and not re.fullmatch(r"\W*(?:en savoir plus|voir(?: l.offre| plus)?|lire(?: la suite| plus)?|postuler|détails?|plus|consulter|découvrir)\W*", ancre, re.I):
                trouves[url][1] = ancre
    if len(ordre) < 5 and cfg.get("plan"):  # dernier recours : le plan du site
        plan = telecharge(base + cfg["plan"], cfg.get("delai", DELAI))
        adresses = re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", plan or "")
        for fils in [x for x in adresses if x.endswith(".xml")][:3]:
            sous = telecharge(fils, cfg.get("delai", DELAI))
            adresses += re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", sous or "")
        for u in adresses:
            if motif.search(u) and u not in trouves:
                trouves[u] = ["", ""]
                ordre.append(u)
        log(f"  plan du site : {len(ordre)} adresse(s) d'offre")
    if cfg.get("tri_id"):
        ordre.sort(key=lambda u: -int((re.findall(r"\d+", u) or ["0"])[-1]))
    return [(u, trouves[u][0], trouves[u][1]) for u in ordre]


def est_burkina(o):
    return o["ville"] != "Burkina Faso" or bool(BURKINA_RE.search(o["title"] + " " + o["desc"]))


def collecte_source(cfg, connues, ignores, auj):
    liens = liens_liste(cfg)
    if not liens:
        log(f"[{cfg['nom']}] aucune offre repérée (site injoignable ou page différente).")
        return []
    if cfg.get("filtre_liste"):
        liens = [x for x in liens if BURKINA_RE.search(x[1]) or (cfg.get("zone_pays") and not x[1].strip())]
    cartes = {u: (t, an) for u, t, an in liens}
    candidats = [u for u, _, _ in liens if u not in connues][:MAX_PAR_SOURCE]
    if cfg.get("sonde") and len(candidats) < MAX_PAR_SOURCE:
        # pages de liste vides (site dynamique) : les annonces sont numérotées, on essaie les numéros récents
        modele, depart = cfg["sonde"]
        motif_id = re.compile(re.escape(modele).replace(r"\{id\}", r"(\d+)"))
        deja = [int(m.group(1)) for u in connues for m in [motif_id.search(u)] if m and cfg["base"] in u]
        haut = max(deja + [depart])
        ids = list(range(haut + 8, haut, -1)) + list(range(haut, haut - 35, -1))
        for i in ids:
            u = cfg["base"] + modele.replace("{id}", str(i))
            if u not in connues and u not in candidats:
                candidats.append(u)
        log(f"  sondage des numéros d'annonce autour de {haut}")
    log(f"[{cfg['nom']}] {len(liens)} offre(s) pour le Burkina repérée(s), {len(candidats)} nouvelle(s) à lire.")
    nouvelles, echecs, essais = [], 0, 0
    for url in candidats:
        if len(nouvelles) >= MAX_PAR_SOURCE or essais >= 30:
            break
        essais += 1
        src = telecharge(url, cfg.get("delai", DELAI))
        if not src and cfg.get("sonde"):
            continue  # numéro inexistant : normal, on passe au suivant
        if not src:
            echecs += 1
            if echecs >= ECHECS_MAX:
                log("  trop d'échecs de suite : arrêt pour cette source.")
                break
            continue
        echecs = 0
        try:
            o = analyse_offre(src, url, dict(cfg, carte=cartes.get(url, ("", ""))[0], ancre=cartes.get(url, ("", ""))[1]))
        except Exception as e:
            log("  page ignorée :", url, e)
            ignores.append(url)
            continue
        raison = ""
        if not o:
            raison = "page sans titre exploitable, offre fermée ou titre générique"
        elif cfg.get("zone_pays") and not o.pop("_bf", False):
            raison = "l'en-tête ne cite pas le Burkina : " + o["title"]
        elif not est_vraie_offre(o):
            raison = "titre générique : " + o["title"]
        elif cfg.get("filtre_page") and not est_burkina(o):
            raison = "hors Burkina : " + o["title"]
        elif o["deadline"] and dt.date.fromisoformat(o["deadline"]) < auj:
            raison = "date limite dépassée : " + o["title"]
        if raison:
            log("  écartée (" + raison + ") :", url)
            ignores.append(url)
            continue
        o.pop("_bf", None)
        o.update({"added": auj.isoformat(), "source": cfg["nom"], "auto": True})
        nouvelles.append(o)
        log("  +", o["title"], "|", o["company"], "|", o["ville"], "|", o["contrat"], "|", o["deadline"] or "sans date")
    return nouvelles


# ------------------------------------------------------------------ fusion
def est_vraie_offre(o):
    t = (o.get("title") or "").lower()
    if re.fullmatch(r"\W*(?:plusieurs\s+)?postes?\W*|\W*cri\s*burkina\W*", t):
        return False
    if not t or t.startswith("emplois burkina") or "offres d'emploi" in t or "offres d’emploi" in t:
        return False
    if (o.get("company") or "").lower() in ("toutes les entreprises",):
        return False
    return True


def cle_doublon(o):
    t = (o.get("title") or "").lower()
    t = re.sub(r"\(?\b(?:f\s*/\s*h|h\s*/\s*f|m\s*/\s*f|f\s*/\s*m)\b\)?", " ", t)  # (F/H), (H/F)…
    t = re.sub(r"\((?:e|e\)|ère|trice|se|h|f)\)", "", t)
    t = re.sub(r"[^a-z0-9]+", " ", t).strip()
    c = re.sub(r"[^a-z0-9]+", " ", (o.get("company") or "").lower()).split()
    return t + "|" + (c[0] if c else "")


def sans_doublons(liste):
    vus, out, rejetees = set(), [], []
    liste = sorted(liste, key=lambda o: 0 if o.get("deadline") else 1)  # à doublon égal, on garde l'offre datée
    for o in liste:
        k = cle_doublon(o)
        if k in vus:
            log("  doublon écarté :", o.get("title"), "|", o.get("company"))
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
    avant = json.dumps([offres, list(data.get("ignores", [])), data.get("collecte")], ensure_ascii=False, sort_keys=True)
    if (data.get("collecte") or 0) < VERSION_COLLECTE:
        # nouvelle version du collecteur : on relit les offres des sources récentes avec les règles corrigées
        refaire = {"bfemploi.com"}
        offres = [o for o in offres if not (o.get("auto") and o.get("source") in refaire)]
        data["ignores"] = [u for u in data.get("ignores", []) if not any(h in u for h in refaire)]
        data["collecte"] = VERSION_COLLECTE

    manuelles = [o for o in offres if not o.get("auto") and garder_manuelle(o, auj)]
    anciennes = [o for o in offres if o.get("auto") and active(o, auj) and est_vraie_offre(o)]
    for o in anciennes:  # corrige les noms déjà enregistrés
        if o.get("company"):
            o["company"] = nettoie_societe(o["company"]) or o["company"]
    ignores = list(data.get("ignores", []))
    connues = {o["url"] for o in offres if o.get("url")} | set(ignores)

    nouvelles = []
    if "emploisburkina.bf" in ACTIVES:
        nouvelles += collecte_emploisburkina(connues, ignores, auj)
    for cfg in SOURCES:
        if cfg["nom"] in ACTIVES:
            try:
                nouvelles += collecte_source(cfg, connues, ignores, auj)
            except Exception as e:  # une source en panne ne doit pas bloquer les autres
                log(f"[{cfg['nom']}] erreur : {e}")

    automatiques, doublons = sans_doublons(nouvelles + anciennes)
    ignores += [u for u in doublons if u and u not in ignores]
    resultat = automatiques + manuelles
    ignores = ignores[-IGNORES_MAX:]
    apres = json.dumps([resultat, ignores, data.get("collecte")], ensure_ascii=False, sort_keys=True)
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


def collecte_emploisburkina(connues, ignores, auj):
    nouvelles = []
    ids = ids_offres()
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
    return nouvelles


if __name__ == "__main__":
    # essais : python collect.py emploisburkina.bf=http://localhost:8790 bfemploi.com=http://localhost:8790/bf
    # (seules les sources nommées sont alors lues ; sans argument, toutes les sources le sont)
    essais = [x for x in sys.argv[1:] if "=" in x]
    if essais:
        ACTIVES = set()
    for arg in essais:
        if True:
            nom, adresse = arg.split("=", 1)
            adresse = adresse.rstrip("/")
            ACTIVES.add(nom)
            PAUSE = 0
            if nom == "emploisburkina.bf":
                BASE = adresse
            for cfg in SOURCES:
                if cfg["nom"] == nom:
                    cfg["base"] = adresse
    sys.exit(main())
