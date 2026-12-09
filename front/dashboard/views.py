"""Pages du front : KPI (gain du mois et ordres ouverts), grille, journal (wallet, réinjections) et logs du bot."""
import calendar
import logging
import re
from datetime import datetime, timezone

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from . import api_client

log = logging.getLogger(__name__)


def bloc(erreurs, titre, fonction, *args):
    """Exécute une partie de page ; en cas d'échec, note l'erreur et renvoie None.

    Ainsi un bloc en panne (API lente, réponse inattendue...) affiche un
    message mais n'empêche jamais le reste de la page de s'afficher.
    """
    try:
        return fonction(*args)
    except api_client.ApiError as e:
        erreurs.append(f"{titre} : {e}")
    except Exception as e:
        log.exception("Bloc %s en erreur", titre)
        erreurs.append(f"{titre} : erreur inattendue ({e.__class__.__name__})")
    return None


def parse_date(texte):
    """Convertit une date de la base du bot (ISO, UTC) en datetime, ou None."""
    try:
        return datetime.fromisoformat(texte)
    except (TypeError, ValueError):
        return None


def duree(depuis):
    """Durée lisible entre une date et maintenant (ex. "2 j 3 h", "45 min")."""
    if depuis is None:
        return ""
    s = int((datetime.now(timezone.utc) - depuis).total_seconds())
    j, s = divmod(s, 86400)
    h, s = divmod(s, 3600)
    m = s // 60
    if j:
        return f"{j} j {h} h"
    if h:
        return f"{h} h {m} min"
    return f"{m} min"


def nombre(x):
    """Affiche un nombre sans notation scientifique (utile pour PEPE : 0.00000419)."""
    try:
        x = float(x)
    except (TypeError, ValueError):
        return x
    if x == int(x):
        return f"{int(x):,}".replace(",", " ")
    return f"{x:.10f}".rstrip("0")


def prix_txt(x):
    """Prix lisible : les très petits prix (PEPE) en ×10⁻⁶ avec 3 chiffres significatifs."""
    try:
        x = float(x)
    except (TypeError, ValueError):
        return x
    if x != 0 and abs(x) < 1e-3:
        return f"{x * 1e6:#.3g}".rstrip(".") + " ×10⁻⁶"
    return nombre(x)


def quantite_txt(x):
    """Quantité lisible : en millions (M) avec 4 chiffres significatifs au-delà du million."""
    try:
        x = float(x)
    except (TypeError, ValueError):
        return x
    if abs(x) >= 1e6:
        m = x / 1e6
        decimales = max(0, 4 - len(str(int(abs(m)))))
        return f"{m:.{decimales}f}".replace(",", " ") + " M"
    return nombre(round(x))


def etat_bot():
    """Infos /health de l'API : date du dernier ordre et ancienneté."""
    sante = api_client.get("/health")
    dernier = parse_date(sante.get("dernier_ordre"))
    return {"dernier_ordre": dernier, "depuis": duree(dernier)}


def montant(x):
    """Montant arrondi à 2 décimales avec espace des milliers (ex. 1 234.57)."""
    return f"{x:,.2f}".replace(",", " ") if x is not None else "?"


def entier(texte, defaut, mini, maxi):
    """Entier lu dans l'URL, ramené entre mini et maxi ; defaut si illisible."""
    try:
        return min(max(int(texte), mini), maxi)
    except (TypeError, ValueError):
        return defaut


def decaler_mois(annee, mois, n):
    """Ajoute n mois (négatif pour reculer) à (annee, mois)."""
    i = annee * 12 + (mois - 1) + n
    return i // 12, i % 12 + 1


def gains_du_mois(request):
    """Gain du mois choisi par client, moyenne par jour et moyenne sur X mois.

    Paramètres d'URL : annee, mois (mois en cours par défaut, jamais dans le
    futur) et nb_mois (X, 3 par défaut). Le mois en cours compte les jours
    écoulés, aujourd'hui inclus ; un mois passé compte tous ses jours.
    """
    maintenant = datetime.now(timezone.utc)
    courant = (maintenant.year, maintenant.month)
    annee = entier(request.GET.get("annee"), courant[0], 2020, 2100)
    mois = entier(request.GET.get("mois"), courant[1], 1, 12)
    if (annee, mois) > courant:
        annee, mois = courant
    nb_mois = entier(request.GET.get("nb_mois"), 3, 1, 60)

    gains = api_client.get("/gains-mois", annee=annee, mois=mois, nb_mois=nb_mois)
    en_cours = (annee, mois) == courant
    jours = maintenant.day if en_cours else calendar.monthrange(annee, mois)[1]

    # Tous les clients ayant un gain sur la période, même nul le mois affiché
    du_mois = {c["id_client"]: c for c in gains["clients"]}
    cumul = {}
    for h in gains["historique"]:
        for c in h["clients"]:
            cu = cumul.setdefault(c["id_client"], {**c, "total": 0.0})
            cu["total"] += c["total"]
            cu["complet"] = cu["complet"] and c["complet"]
    clients = []
    for id_client in sorted(cumul):
        cu = cumul[id_client]
        c = du_mois.get(id_client, {**cu, "total": 0.0, "complet": True, "strategies": []})
        for s in c["strategies"]:
            s["gain_txt"] = montant(s["gain"])
            s["gain_base_txt"] = montant(s["gain_base"])
        c["total_txt"] = montant(c["total"])
        c["par_jour_txt"] = montant(c["total"] / jours)
        c["moyenne_txt"] = montant(cu["total"] / nb_mois)
        c["moyenne_complete"] = cu["complet"]
        clients.append(c)

    def lien(a, m):
        return f"?annee={a}&mois={m}&nb_mois={nb_mois}"

    precedent = decaler_mois(annee, mois, -1)
    suivant = decaler_mois(annee, mois, 1)
    debut = decaler_mois(annee, mois, -(nb_mois - 1))
    return {
        "annee": annee, "mois": mois, "nb_mois": nb_mois, "jours": jours,
        "en_cours": en_cours, "clients": clients,
        "debut_txt": f"{debut[1]:02d}/{debut[0]}",
        "lien_precedent": lien(*precedent),
        "lien_suivant": None if en_cours else lien(*suivant),
        "lien_courant": None if en_cours else lien(*courant),
    }


SEUIL_PETIT_SOLDE = 1.0  # EUR : en dessous, l'actif est regroupé dans « petits soldes »


def portefeuilles():
    """Portefeuilles Binance (route /wallets), mis en forme pour la page KPI.

    Une erreur ici n'empêche pas le reste de la page de s'afficher : elle est
    renvoyée dans "erreur" et montrée dans la carte Portefeuille uniquement.
    """
    try:
        w = api_client.get("/wallets")
    except api_client.ApiError as e:
        return {"erreur": str(e)}
    for c in w["comptes"]:
        for a in c["actifs"]:
            a["libre_txt"] = nombre(a["libre"])
            a["bloque_txt"] = nombre(a["bloque"]) if a["bloque"] else ""
            a["total_txt"] = nombre(a["total"])
            a["eur_txt"] = montant(a["eur"])
            a["usdt_txt"] = montant(a["usdt"])
        c["principaux"] = [a for a in c["actifs"] if a["eur"] is None or a["eur"] >= SEUIL_PETIT_SOLDE]
        c["petits"] = [a for a in c["actifs"] if a["eur"] is not None and a["eur"] < SEUIL_PETIT_SOLDE]
        c["petits_eur_txt"] = montant(sum(a["eur"] for a in c["petits"]))
        c["total_eur_txt"] = montant(c["total_eur"])
        c["total_usdt_txt"] = montant(c["total_usdt"])
    w["total_eur_txt"] = montant(w["total_eur"])
    w["total_usdt_txt"] = montant(w["total_usdt"])
    w["maj_dt"] = parse_date(w.get("maj"))
    return w


def ordres_ouverts():
    """Stratégies actives avec leurs ordres ouverts, mis en forme."""
    strategies = []
    for strat in api_client.get("/strategies", actif="true"):
        ordres = api_client.get(f"/strategies/{strat['symbol']}/open-orders")
        for o in ordres:
            debut = parse_date(o["date_debut"])
            o["ouvert_le"] = debut
            o["ouvert_depuis"] = duree(debut)
            o["limite_txt"] = nombre(o["limite"])
            o["montant_txt"] = nombre(o["montant"])
        strategies.append({**strat, "ordres": ordres})
    return strategies


def reserves_strategies():
    """Réserves hors grille et moyennes mobiles 1h des stratégies actives, mises en forme."""
    resultats = []
    for strat in api_client.get("/strategies", actif="true"):
        d = api_client.get(f"/strategies/{strat['symbol']}/reserves")
        r, m = d["reserves"], d["moyennes"]
        r["seuil_txt"] = montant(r.get("seuil"))
        if not r.get("erreur"):
            r["wallet_cotation_txt"] = montant(r["wallet_cotation"])
            r["grille_cotation_txt"] = montant(r["grille_cotation"])
            r["reserve_cotation_txt"] = montant(r["reserve_cotation"])
            r["wallet_actif_txt"] = quantite_txt(r["wallet_actif"])
            r["grille_actif_txt"] = quantite_txt(r["grille_actif"])
            r["reserve_actif_txt"] = quantite_txt(r["reserve_actif"])
            r["reserve_actif_valeur_txt"] = montant(r["reserve_actif_valeur"])
            r["prix_txt"] = prix_txt(r["prix"])
            r["maj_dt"] = parse_date(r.get("maj"))
        v = m.get("valeurs")
        if v:
            v["ma7_txt"], v["ma25_txt"] = prix_txt(v["ma7"]), prix_txt(v["ma25"])
            v["ouverture_dt"] = parse_date(v["ouverture"])
        try:
            p = api_client.get(f"/strategies/{strat['symbol']}")
            strat["source_reinjection"] = p.get("source_reinjection")
            strat["suspendue_dt"] = parse_date(p.get("reinjection_suspendue"))
        except api_client.ApiError:
            pass
        resultats.append({**strat, "reserves": r, "moyennes": m})
    return resultats


def hors_grille_strategies(request):
    """Capital hors de la grille (4.6) des stratégies actives, sur le mois de la carte Gain du mois.

    Une série par jour du mois (jusqu'à aujourd'hui pour le mois en cours) : variation du jour
    (barres) et cumul en fin de journée (courbe, reporté les jours sans vente, vide avant le
    début du suivi). Totaux du mois : bénéfice non réinjecté, capital pris dans la réserve, solde.
    """
    maintenant = datetime.now(timezone.utc)
    courant = (maintenant.year, maintenant.month)
    annee = entier(request.GET.get("annee"), courant[0], 2020, 2100)
    mois = entier(request.GET.get("mois"), courant[1], 1, 12)
    if (annee, mois) > courant:
        annee, mois = courant
    nb_jours = maintenant.day if (annee, mois) == courant else calendar.monthrange(annee, mois)[1]
    resultats = []
    for strat in api_client.get("/strategies", actif="true"):
        d = api_client.get(f"/strategies/{strat['symbol']}/hors-grille", annee=annee, mois=mois)
        if not d["migration"]:
            resultats.append({**strat, "migration": False})
            continue
        debut_suivi = (d["debut_suivi"] or "9999")[:10]
        par_jour = {j["jour"]: j for j in d["jours"]}
        serie, cumul = [], d["cumul_debut"]
        for n in range(1, nb_jours + 1):
            jour = f"{annee}-{mois:02d}-{n:02d}"
            j = par_jour.get(jour)
            if j:
                cumul = j["cumul"]
            suivi = jour >= debut_suivi
            serie.append({"jour": n, "variation": j["variation"] if j else 0.0,
                          "benefice": j["benefice"] if j else 0.0, "reinjection": j["reinjection"] if j else 0.0,
                          "nb": j["nb"] if j else 0, "cumul": cumul if suivi else None})
        benefice = sum(j["benefice"] for j in d["jours"])
        reinjection = sum(j["reinjection"] for j in d["jours"])
        resultats.append({**strat, "migration": True, "suivi": d["debut_suivi"] is not None,
                          "debut_suivi_dt": parse_date(d["debut_suivi"]),
                          "benefice_txt": montant(benefice), "reinjection_txt": montant(reinjection),
                          "solde": benefice - reinjection, "solde_txt": montant(benefice - reinjection),
                          "cumul": d["cumul_fin"], "cumul_txt": montant(d["cumul_fin"]),
                          "nb": sum(j["nb"] for j in d["jours"]),
                          "graphe": {"mois": f"{mois:02d}/{annee}", "devise": strat.get("devise2"), "jours": serie}})
    return resultats


@login_required
def kpi(request):
    """Page KPI : gain du mois, capital hors grille, portefeuilles Binance, réserves et moyennes mobiles, ordres ouverts.

    Chaque bloc est indépendant : une erreur dans l'un est affichée en haut
    de page sans empêcher les autres de s'afficher.
    """
    erreurs = []
    contexte = {
        "bot": bloc(erreurs, "Dernier ordre", etat_bot),
        "gains": bloc(erreurs, "Gain du mois", gains_du_mois, request),
        "wallets": bloc(erreurs, "Portefeuille", portefeuilles),
        "reserves": bloc(erreurs, "Réserves", reserves_strategies) or [],
        "hors_grille": bloc(erreurs, "Capital hors grille", hors_grille_strategies, request) or [],
        "strategies": bloc(erreurs, "Ordres ouverts", ordres_ouverts) or [],
    }
    contexte["hors_grille_graphes"] = [h.get("graphe") for h in contexte["hors_grille"]]
    contexte["erreur"] = " · ".join(erreurs) or None
    return render(request, "dashboard/kpi.html", contexte)


SYMBOLE_VALIDE = re.compile(r"^[A-Za-z0-9_]{2,40}$")  # ex. PEPEEUR_N91, EURUSDT_seb


def courbes_wallet_par_prix(lignes):
    """Une courbe par prix d'exécution d'ordre LIMIT, s'il a été exécuté au moins deux fois.

    Points : (date, valeur du wallet du journal, sens), du plus ancien au plus récent.
    Les ordres au marché et les lignes sans valeur de wallet sont ignorés.
    """
    par_prix = {}
    for l in lignes:
        if l.get("type_ordre") != "LIMIT" or l.get("prix_execution") is None or l.get("valeur_wallet") is None:
            continue
        cle = float(f"{l['prix_execution']:.12g}")  # même prix limite, sans bruit de flottant
        par_prix.setdefault(cle, []).append({"date": l["date"], "valeur": l["valeur_wallet"], "sens": l["sens"]})
    courbes = []
    for prix, points in par_prix.items():
        if len(points) < 2:
            continue
        points.sort(key=lambda p: p["date"])
        courbes.append({"prix": prix, "prix_txt": prix_txt(prix), "points": points})
    courbes.sort(key=lambda c: c["prix"], reverse=True)
    return courbes


@login_required
def wallet_par_prix(request):
    """JSON du graphique « valeur du wallet par prix exécuté » (page KPI), chargé au clic sur le bouton."""
    symbol = request.GET.get("symbol", "")
    if not SYMBOLE_VALIDE.match(symbol):
        return JsonResponse({"erreur": "symbole invalide"}, status=400)
    try:
        lignes = api_client.get(f"/strategies/{symbol}/journal-wallet", limit=5000)
    except api_client.ApiError as e:
        return JsonResponse({"erreur": str(e)}, status=502)
    return JsonResponse({"symbol": symbol, "nb_lignes": len(lignes), "courbes": courbes_wallet_par_prix(lignes)})


FRAIS_BROKER = 0.00075  # 0,075 % de frais Binance, payés sur l'achat ET sur la vente


def gain_aller_retour(palier, dessus):
    """Gain net d'un achat au palier puis d'une vente au palier du dessus.

    Même quantité (bet du palier) : achat au prix du palier, vente au prix
    du palier du dessus, moins FRAIS_BROKER sur le montant de chacun des deux
    ordres. None pour le dernier palier (pas de palier au-dessus).
    """
    if dessus is None or palier["prix"] is None or dessus["prix"] is None or palier["bet"] is None:
        return None
    achat = palier["bet"] * palier["prix"]
    vente = palier["bet"] * dessus["prix"]
    return vente - achat - FRAIS_BROKER * (achat + vente)


def paliers_quantite(ordre):
    """Paliers dont le bet compose la quantité d'un ordre ouvert (cf. bininterface).

    L'ordre est enregistré sur le palier de son PRIX (id_ecart). Sa quantité
    vient d'autres paliers selon le sens et le niveau :
      - vente : paliers sous le prix, 1 (niveaux 1-2), 2 (niveau 3) ou 3 (niveau 4) ;
      - achat : palier du prix et au-dessus, 1, 2 ou 3 paliers de même.
    """
    n = int(ordre["niveau"] or 1)
    k = 1 if n <= 2 else (2 if n == 3 else 3)
    s = ordre["id_ecart"]
    return list(range(s - k, s)) if ordre["sens"] == "SELL" else list(range(s, s + k))


@login_required
def grille(request):
    """Tableau et graphique ecart_bet d'une stratégie : prix, quantité et valeur par palier.

    Seules les stratégies de settings.KRYPTO_GRILLE_SYMBOLS sont proposées
    (PEPEEUR_N91 par défaut, modifiable dans .env). Pour chaque ordre ouvert,
    la case prix de son palier est surlignée, ainsi que les paliers qui
    fournissent sa quantité (pour une vente : le palier du dessous).
    """
    autorises = settings.KRYPTO_GRILLE_SYMBOLS
    symbol = request.GET.get("symbol")
    if symbol not in autorises:
        symbol = autorises[0] if autorises else None
    contexte = {"erreur": None, "symbols": autorises, "symbol": symbol, "paliers": [], "strat": None}
    if symbol is None:
        contexte["erreur"] = "Aucune stratégie configurée (KRYPTO_GRILLE_SYMBOLS)."
        return render(request, "dashboard/grille.html", contexte)
    try:
        strat = contexte["strat"] = api_client.get(f"/strategies/{symbol}")
        if strat.get("capital_injecte") is not None:
            strat["capital_injecte_txt"] = montant(strat["capital_injecte"])
        ouverts = api_client.get(f"/strategies/{symbol}/open-orders")
        paliers = api_client.get(f"/strategies/{symbol}/grid")
        par_id = {p["id"]: p for p in paliers}
        for p in paliers:
            p["prix_txt"] = prix_txt(p["prix"])
            p["bet_txt"] = quantite_txt(p["bet"])
            p["valeur"] = p["prix"] * p["bet"]
            p["valeur_txt"] = montant(p["valeur"])
        cumul = 0.0
        for p in paliers:  # du palier le plus bas au plus haut (ordre de l'API)
            cumul += p["valeur"]
            p["cumul_txt"] = montant(cumul)
            p["gain"] = gain_aller_retour(p, par_id.get(p["id"] + 1))
            p["gain_txt"] = montant(p["gain"]) if p["gain"] is not None else ""
            p["chrono_txt"] = duree(parse_date(p.get("eloigne_depuis")))
            p["source"] = bool(p.get("source_depuis"))
        for p in paliers:
            p["prix_de"] = p["quantite_de"] = p["ordre"] = None
            p["suite"] = False
        for o in ouverts:
            o["montant_txt"] = quantite_txt(o["montant"])
            o["prix_txt"] = prix_txt(o["limite"])
            if o["id_ecart"] in par_id:
                par_id[o["id_ecart"]]["prix_de"] = o["sens"]
            ids = [i for i in paliers_quantite(o) if i in par_id]
            for i in ids:
                par_id[i]["quantite_de"] = o["sens"]
                par_id[i]["suite"] = True
            if ids:
                # Libellé complet sur le palier de quantité le plus proche du prix
                proche = par_id[min(ids, key=lambda i: abs(i - o["id_ecart"]))]
                proche["ordre"], proche["suite"] = o, False
        surlignes = [p for p in paliers if p["prix_de"] or p["quantite_de"]]
        if surlignes:
            surlignes[0]["ancre"] = True  # cible du lien « aller aux ordres ouverts »
        contexte["paliers"] = paliers
        contexte["nb_ouverts"] = len(ouverts)
        contexte["graphe"] = {
            "devise1": strat["devise1"], "devise2": strat["devise2"],
            "paliers": [{"id": p["id"], "prix": p["prix"] or 0, "bet": p["bet"] or 0, "gain": p["gain"],
                         "prix_de": p["prix_de"], "quantite_de": p["quantite_de"]}
                        for p in paliers],
            "ordres": [{"sens": o["sens"], "id_ecart": o["id_ecart"], "niveau": o["niveau"],
                        "prix": o["limite"], "montant": o["montant"]} for o in ouverts],
        }
    except api_client.ApiError as e:
        contexte["erreur"] = str(e)
    if contexte["paliers"]:
        apercu_reduction(request, symbol, contexte)
    erreurs = []
    contexte["reinjection"] = bloc(erreurs, "Barème de réinjection", bareme_reinjection)
    contexte["erreur_reinjection"] = erreurs[0] if erreurs else None
    return render(request, "dashboard/grille.html", contexte)


def sources_translation(symbol, contexte):
    """Étape 4 : sources de translation éligibles et journal des ruptures (contexte["translation"])."""
    erreurs = []
    d = bloc(erreurs, "Sources de translation", api_client.get, f"/strategies/{symbol}/sources")
    ruptures = bloc(erreurs, "Journal des ruptures",
                    lambda: api_client.get(f"/strategies/{symbol}/journal-ruptures", limit=50)) or []
    for s in (d or {}).get("sources", []):
        s["gain_txt"] = montant(s["gain"]) if s.get("gain") is not None else ""
        s["prix_txt"] = prix_txt(s["prix"])
        s["source_dt"] = parse_date(s["source_depuis"])
        s["chrono_txt"] = duree(parse_date(s["eloigne_depuis"]))
    for r in ruptures:
        r["date_dt"] = parse_date(r["date"])
        r["gain_txt"] = montant(r["gain"]) if r.get("gain") is not None else ""
        r["prix_txt"] = prix_txt(r["prix_courant"]) if r.get("prix_courant") is not None else ""
        debut, fin = parse_date(r.get("source_depuis")), parse_date(r["date"])
        r["duree_txt"] = ""
        if r["evenement"] == "fin" and debut and fin:
            h = (fin - debut).total_seconds() / 3600
            r["duree_txt"] = f"{h / 24:.1f} j" if h >= 48 else f"{h:.0f} h"
    contexte["translation"] = {"sources": (d or {}).get("sources", []), "palier_courant": (d or {}).get("palier_courant"),
                               "migration": (d or {}).get("migration_etape4", False), "ruptures": ruptures,
                               "erreurs": erreurs}


CHAMPS_TR = {"tr_distance": ("distance minimale", int, 1, 100), "tr_duree": ("durée minimale", float, 0, 10000),
             "tr_gain_min": ("gain minimal", float, 0, 100000)}
CHAMPS_TR2 = {"tr_plancher": ("plancher de la source", float, 0, 100000), "tr_ordre_mini": ("ordre minimal", float, 5, 1000)}
MODES_TRANSLATION = {"off": "off (aucun déplacement)",
                     "observation": "observation (déplacement simulé dans le journal)",
                     "actif": "actif (déplacements réels)"}


def lignes_translation(lignes):
    """Mise en forme des décisions de déplacement du pic (colonnes tr_* du journal des réinjections)."""
    import json
    for l in lignes:
        l["date_dt"] = parse_date(l["date"])
        for c in ("benefice", "local", "tr_gain_source_avant", "tr_gain_source_apres", "tr_cout", "tr_vertical",
                  "tr_cout_reel"):
            l[c + "_txt"] = montant(l[c]) if l.get(c) is not None else ""
        l["tr_q_txt"] = quantite_txt(l["tr_q"]) if l.get("tr_q") else ""
        l["tr_prix_exec_txt"] = prix_txt(l["tr_prix_exec"]) if l.get("tr_prix_exec") else ""
        try:
            recepteurs = json.loads(l.get("tr_recepteurs") or "[]")
        except ValueError:
            recepteurs = []
        for r in recepteurs:
            r["q_txt"] = quantite_txt(r.get("q"))
            r["gain_avant_txt"], r["gain_apres_txt"] = montant(r.get("gain_avant")), montant(r.get("gain_apres"))
            r["cout_txt"] = montant(r.get("cout"))
            r["valeur_ordre_txt"] = montant(r["valeur_ordre"]) if r.get("valeur_ordre") is not None else ""
        l["recepteurs"] = recepteurs
        l["avec_ordre"] = any(r.get("ordre") for r in recepteurs)
        try:
            sources = json.loads(l.get("tr_sources") or "[]")
        except ValueError:
            sources = []
        if not sources and l.get("tr_source") is not None:
            # Lignes d'avant 4.4 : une seule source, colonnes tr_source / tr_gain_source_*
            sources = [{"source": l["tr_source"], "position": l.get("tr_position"), "distance": l.get("tr_distance"),
                        "gain_avant": l.get("tr_gain_source_avant"), "gain_apres": l.get("tr_gain_source_apres"),
                        "q": l.get("tr_q"), "cout": l.get("tr_cout"), "nature": l.get("tr_nature")}]
        for s in sources:
            s["gain_avant_txt"], s["gain_apres_txt"] = montant(s.get("gain_avant")), montant(s.get("gain_apres"))
            s["q_txt"] = quantite_txt(s.get("q")) if s.get("q") else ""
            s["cout_txt"] = montant(s.get("cout")) if s.get("cout") is not None else ""
        l["sources"] = sources
        # Ordre au marché réellement passé : un seul, net des achats et des ventes des receveurs
        net = sum((r.get("q_ordre", r.get("q")) or 0) * (1 if r.get("ordre") == "BUY" else -1)
                  for r in recepteurs if r.get("ordre"))
        l["ordre_net"] = ("achat" if net > 0 else "vente") if net else ""
        l["ordre_net_q_txt"] = quantite_txt(abs(net)) if net else ""
        l["ordre_compense"] = l["avec_ordre"] and not net
    return lignes


@login_required
@require_POST
def modifier_translation(request):
    """Enregistre les paramètres de détection des sources de translation via l'API."""
    symbol = request.POST.get("symbol")
    if symbol not in settings.KRYPTO_GRILLE_SYMBOLS:
        messages.error(request, "Stratégie non autorisée.")
        return redirect("/pic/")
    params = {}
    if request.POST.get("translation") in MODES_TRANSLATION:
        params["translation"] = request.POST["translation"]
    if "tr_notif_present" in request.POST:
        params["tr_notif_observation"] = 1 if request.POST.get("tr_notif_observation") else 0
    try:
        for champ, (libelle, type_, mini, maxi) in {**CHAMPS_TR, **CHAMPS_TR2}.items():
            valeur = nombre_saisi(request.POST.get(champ))
            if valeur is not None:
                if not mini <= valeur <= maxi or (type_ is int and valeur != int(valeur)):
                    raise ValueError(f"{libelle} : {'un entier ' if type_ is int else ''}de {mini:g} à {maxi:g}")
                params[champ] = type_(valeur)
        if not params:
            raise ValueError("aucun paramètre")
        r = api_client.post(f"/strategies/{symbol}/translation", params, timeout=40)
        if any(k in params for k in CHAMPS_TR):
            messages.success(request, f"Sources : distance {r['tr_distance']} paliers, durée {r['tr_duree']:g} h, "
                                      f"gain > {r['tr_gain_min']:g}. Effet à la prochaine réévaluation du bot (dans l'heure).")
        else:
            messages.success(request, f"Déplacement du pic : {r['translation']}, plancher {r['tr_plancher']:g}, "
                                      f"ordre minimal {r['tr_ordre_mini']:g}, "
                                      f"notification des simulations {'oui' if r['tr_notif_observation'] else 'non'}. "
                                      "Effet à la prochaine vente.")
    except ValueError as e:
        messages.error(request, f"Paramètres invalides : {e}")
    except api_client.ApiError as e:
        messages.error(request, str(e))
    return redirect(f"/pic/?symbol={symbol}")


STATUTS_REDUCTION = {
    "modifie": "réduit",
    "deja_inferieur": "inchangé : bet déjà inférieur ou égal",
    "ordre_ouvert": "inchangé : palier utilisé par un ordre ouvert",
    "valeur_trop_faible": "inchangé : valeur sous 6, Binance refuserait l'ordre",
    "sans_palier_dessus": "inchangé : pas de palier au-dessus",
    "gain_impossible": "inchangé : écart de prix trop faible face aux frais",
}


def lire_reduction(source):
    """Lit gain / de / a (formulaire de réduction des bets). Renvoie un dict ou lève ValueError."""
    try:
        gain = float(source.get("gain", "").replace(",", ".").strip())
        de, a = int(source.get("de", "")), int(source.get("a", ""))
    except ValueError:
        raise ValueError("gain (nombre) et paliers (entiers) obligatoires") from None
    if not gain > 0:
        raise ValueError("le gain doit être strictement positif")
    if de > a:
        raise ValueError("le palier de début doit être inférieur ou égal au palier de fin")
    return {"gain": gain, "de": de, "a": a}


def apercu_reduction(request, symbol, contexte):
    """Remplit le contexte avec l'aperçu de la réduction des bets si le formulaire est rempli."""
    contexte["reduction"] = {"gain": request.GET.get("gain", ""), "de": request.GET.get("de", ""),
                             "a": request.GET.get("a", "")}
    if not request.GET.get("gain"):
        return
    try:
        params = lire_reduction(request.GET)
    except ValueError as e:
        contexte["erreur_reduction"] = f"Paramètres invalides : {e}"
        return
    try:
        lignes = api_client.get(f"/strategies/{symbol}/grid/reduction", **params)
    except api_client.ApiError as e:
        contexte["erreur_reduction"] = str(e)
        return
    for l in lignes:
        l["prix_txt"] = prix_txt(l["prix"])
        l["bet_txt"] = quantite_txt(l["bet"])
        l["nouveau_bet_txt"] = quantite_txt(l["nouveau_bet"]) if l["nouveau_bet"] is not None else ""
        l["statut_txt"] = STATUTS_REDUCTION.get(l["statut"], l["statut"])
    contexte["apercu"] = lignes
    contexte["apercu_params"] = params
    contexte["nb_reduits"] = sum(1 for l in lignes if l["nouveau_bet"] is not None)


@login_required
@require_POST
def reduire_bets(request):
    """Applique la réduction des bets via l'API (bot mis en pause le temps de l'écriture)."""
    symbol = request.POST.get("symbol")
    suite = "/grille/"
    if symbol in settings.KRYPTO_GRILLE_SYMBOLS:
        suite += "?symbol=" + symbol
        try:
            params = lire_reduction(request.POST)
            r = api_client.post(f"/strategies/{symbol}/grid/reduction", params, timeout=40)
            messages.success(request, f"{r['modifies']} bet(s) réduit(s) sur les paliers {params['de']} à "
                                      f"{params['a']} (détail dans le journal DEBUG).")
        except ValueError as e:
            messages.error(request, f"Paramètres invalides : {e}")
        except api_client.ApiError as e:
            messages.error(request, str(e))
    else:
        messages.error(request, "Stratégie non autorisée.")
    return redirect(suite)


MODES_REINJECTION = {"EUR": "EUR (comportement historique)",
                     "observation": "observation (EUR, décision auto simulée dans le journal)",
                     "auto": "auto (PEPE si MA7 > MA25, selon les réserves)"}
CHOIX_INSUFFISANT = {"suspendre": "laisser suspendu", "eur_negatif": "reprendre en EUR même en négatif"}
MODES_EQUILIBRAGE = {"off": "off (réinjection normale)",
                     "observation": "observation (décision simulée dans le journal)",
                     "actif": "actif (emprunt au voisin plus fort)"}
CHAMPS_EQ = {"eq_distance": ("distance maximale", int, 1, 10), "eq_ecart": ("écart minimal", float, 0, 500),
             "eq_seuil": ("seuil d'objectif", float, 0.01, 100000), "eq_ordre_mini": ("ordre minimal", float, 5, 1000),
             "eq_declenchement": ("déclenchement", float, 0, 500), "eq_marge_plancher": ("marge du plancher", float, 0, 100000)}
MOTIFS = {"grille": "grille", "up": "up", "financement": "financement réinj.", "solde partiel": "solde partiel",
          "équilibrage": "équilibrage", "translation": "déplacement du pic"}


def symbole_autorise(request, source):
    """Stratégie demandée si elle est dans KRYPTO_GRILLE_SYMBOLS, sinon la première (ou None)."""
    autorises = settings.KRYPTO_GRILLE_SYMBOLS
    symbol = source.get("symbol")
    if symbol not in autorises:
        symbol = autorises[0] if autorises else None
    return symbol, autorises


def nombre_saisi(texte):
    """Nombre saisi dans un formulaire (virgule acceptée), ou None si vide. ValueError si illisible."""
    texte = (texte or "").strip().replace(",", ".").replace(" ", "")
    return float(texte) if texte else None


def lignes_journal_wallet(lignes):
    """Mise en forme du journal du wallet ; Δ valeur = écart avec la ligne affichée juste en dessous."""
    for k, l in enumerate(lignes):
        l["date_dt"] = parse_date(l["date"])
        l["motif_txt"] = MOTIFS.get(l["motif"], l["motif"] or "")
        l["prix_execution_txt"] = prix_txt(l["prix_execution"]) if l["prix_execution"] is not None else ""
        l["quantite_txt"] = quantite_txt(l["quantite"]) if l["quantite"] is not None else ""
        l["prix_marche_txt"] = prix_txt(l["prix_marche"]) if l["prix_marche"] is not None else ""
        for c in ("wallet_devise2", "valeur_wallet", "reserve_devise2"):
            l[c + "_txt"] = montant(l[c]) if l[c] is not None else ""
        for c in ("wallet_devise1", "reserve_devise1"):
            l[c + "_txt"] = quantite_txt(l[c]) if l[c] is not None else ""
        suivante = lignes[k + 1] if k + 1 < len(lignes) else None
        if suivante and l["valeur_wallet"] is not None and suivante["valeur_wallet"] is not None:
            l["delta"] = l["valeur_wallet"] - suivante["valeur_wallet"]
            l["delta_txt"] = ("+" if l["delta"] >= 0 else "") + montant(l["delta"])
    return lignes


def lignes_journal_reinjection(lignes):
    """Mise en forme du journal des réinjections."""
    for l in lignes:
        l["date_dt"] = parse_date(l["date"])
        for c in ("benefice", "local", "up", "down", "capital_injecte", "reserve_devise2", "up_epargne"):
            l[c + "_txt"] = montant(l[c]) if l.get(c) is not None else ""
        for c in ("qte_local", "qte_devise1_vendue", "reserve_devise1", "eq_q"):
            l[c + "_txt"] = quantite_txt(l[c]) if l.get(c) else ""
        for c in ("eq_gain_cible_avant", "eq_gain_cible_apres", "eq_gain_preteur_avant", "eq_gain_preteur_apres",
                  "eq_cout", "eq_vertical"):
            l[c + "_txt"] = montant(l[c]) if l.get(c) is not None else ""
        l["ma_txt"] = (f"{prix_txt(l['ma7'])} / {prix_txt(l['ma25'])}"
                       if l.get("ma7") is not None and l.get("ma25") is not None else "")
        l["taux_txt"] = " / ".join(f"{float(t):g} %" for t in (l.get("taux_local"), l.get("taux_up"), l.get("taux_down"))
                                   if t is not None)
    return lignes


@login_required
def journal(request):
    """Journal : source de la réinjection (réglage), journal des réinjections et journal du wallet.

    L'équilibrage et le déplacement du pic ont leurs propres pages.

    Tout est lu dans la base via l'API (jamais Binance). Le filtre de prix ne
    garde que les lignes du wallet enregistrées à ± tolérance % d'un prix, pour
    comparer la valeur du wallet entre deux passages au même prix.
    """
    symbol, autorises = symbole_autorise(request, request.GET)
    contexte = {"erreur": None, "symbols": autorises, "symbol": symbol, "modes": MODES_REINJECTION,
                "choix_insuffisant": CHOIX_INSUFFISANT, "filtre": {"prix": request.GET.get("prix", ""),
                                                                   "tolerance": request.GET.get("tolerance", "1")}}
    if symbol is None:
        contexte["erreur"] = "Aucune stratégie configurée (KRYPTO_GRILLE_SYMBOLS)."
        return render(request, "dashboard/journal.html", contexte)
    erreurs = []
    try:
        prix = nombre_saisi(contexte["filtre"]["prix"])
        tolerance = nombre_saisi(contexte["filtre"]["tolerance"]) or 1.0
        if prix is not None and prix >= 1e-3:
            prix = prix * 1e-6  # saisi en ×10⁻⁶ comme affiché
    except ValueError:
        prix, tolerance = None, 1.0
        erreurs.append("Filtre de prix illisible : ignoré")
    contexte["filtre"]["actif"] = prix is not None
    contexte["filtre"]["prix_txt"] = prix_txt(prix) if prix is not None else ""
    strat = contexte["strat"] = bloc(erreurs, "Stratégie", api_client.get, f"/strategies/{symbol}")
    if strat:
        strat["mode_txt"] = MODES_REINJECTION.get(strat.get("source_reinjection"), strat.get("source_reinjection"))
        strat["choix_txt"] = CHOIX_INSUFFISANT.get(strat.get("si_reserves_insuffisantes"), "")
        strat["suspendue_dt"] = parse_date(strat.get("reinjection_suspendue"))
    contexte["reinjections"] = lignes_journal_reinjection(
        bloc(erreurs, "Journal des réinjections", api_client.get, f"/strategies/{symbol}/journal-reinjection",
             ) or [])
    contexte["wallet"] = lignes_journal_wallet(
        bloc(erreurs, "Journal du wallet", lambda: api_client.get(
            f"/strategies/{symbol}/journal-wallet", prix=prix, tolerance=tolerance if prix else None)) or [])
    contexte["erreur"] = " · ".join(erreurs) or None
    return render(request, "dashboard/journal.html", contexte)


@login_required
def equilibrage(request):
    """Équilibrage : réglages et décisions (lignes du journal des réinjections en mode actif ou observation)."""
    symbol, autorises = symbole_autorise(request, request.GET)
    contexte = {"erreur": None, "symbols": autorises, "symbol": symbol, "modes_eq": MODES_EQUILIBRAGE, "decisions": []}
    if symbol is None:
        contexte["erreur"] = "Aucune stratégie configurée (KRYPTO_GRILLE_SYMBOLS)."
        return render(request, "dashboard/equilibrage.html", contexte)
    erreurs = []
    contexte["strat"] = bloc(erreurs, "Stratégie", api_client.get, f"/strategies/{symbol}")
    contexte["decisions"] = lignes_journal_reinjection(
        bloc(erreurs, "Décisions d'équilibrage", lambda: api_client.get(
            f"/strategies/{symbol}/journal-reinjection", equilibrage="true")) or [])
    contexte["erreur"] = " · ".join(erreurs) or None
    return render(request, "dashboard/equilibrage.html", contexte)


@login_required
def pic(request):
    """Déplacement du pic (translation) : réglages de détection, sources éligibles et journal des ruptures."""
    symbol, autorises = symbole_autorise(request, request.GET)
    contexte = {"erreur": None, "symbols": autorises, "symbol": symbol}
    if symbol is None:
        contexte["erreur"] = "Aucune stratégie configurée (KRYPTO_GRILLE_SYMBOLS)."
        return render(request, "dashboard/pic.html", contexte)
    erreurs = []
    strat = contexte["strat"] = bloc(erreurs, "Stratégie", api_client.get, f"/strategies/{symbol}")
    if strat:
        strat["tr_cout_paye_txt"] = montant(strat.get("tr_cout_paye") or 0)
        strat["tr_cout_reconnu_txt"] = montant(strat.get("tr_cout_reconnu") or 0)
    contexte["modes_tr"] = MODES_TRANSLATION
    sources_translation(symbol, contexte)
    contexte["deplacements"] = lignes_translation(
        bloc(erreurs, "Déplacements", lambda: api_client.get(
            f"/strategies/{symbol}/journal-reinjection", translation="true")) or [])
    contexte["erreur"] = " · ".join(erreurs) or None
    return render(request, "dashboard/pic.html", contexte)


@login_required
@require_POST
def modifier_reinjection(request):
    """Enregistre la source de réinjection (et le choix en cas de réserves insuffisantes) via l'API."""
    symbol, _ = symbole_autorise(request, request.POST)
    if symbol is None or request.POST.get("symbol") != symbol:
        messages.error(request, "Stratégie non autorisée.")
        return redirect("/journal/")
    params = {}
    if request.POST.get("source_reinjection") in MODES_REINJECTION:
        params["source_reinjection"] = request.POST["source_reinjection"]
    if request.POST.get("si_reserves_insuffisantes") in CHOIX_INSUFFISANT:
        params["si_reserves_insuffisantes"] = request.POST["si_reserves_insuffisantes"]
    if request.POST.get("equilibrage") in MODES_EQUILIBRAGE:
        params["equilibrage"] = request.POST["equilibrage"]
    try:
        for champ, (libelle, type_, mini, maxi) in CHAMPS_EQ.items():
            valeur = nombre_saisi(request.POST.get(champ))
            if valeur is not None:
                if not mini <= valeur <= maxi or (type_ is int and valeur != int(valeur)):
                    raise ValueError(f"{libelle} : {'un entier ' if type_ is int else ''}de {mini:g} à {maxi:g}")
                params[champ] = type_(valeur)
        ecart = nombre_saisi(request.POST.get("ecart_min_ma"))
        if ecart is not None:
            if not 0 <= ecart <= 50:
                raise ValueError("l'écart doit être entre 0 et 50 %")
            params["ecart_min_ma"] = ecart
        if not params:
            raise ValueError("aucun paramètre")
        r = api_client.post(f"/strategies/{symbol}/reinjection", params, timeout=40)
        if any(k == "equilibrage" or k in CHAMPS_EQ for k in params):
            messages.success(request, f"Équilibrage : {r['equilibrage']}, prêteurs à {r['eq_distance']} paliers au plus, "
                                      f"déclenchement {r['eq_declenchement']:g} %, écart {r['eq_ecart']:g} %, seuil {r['eq_seuil']:g} "
                                      f"(+ marge {r['eq_marge_plancher']:g}), ordre minimal "
                                      f"{r['eq_ordre_mini']:g}. Effet à la prochaine vente.")
        else:
            messages.success(request, f"Réinjection : source {r['source_reinjection']}, écart MA {r['ecart_min_ma']:g} %, "
                                      f"si réserves insuffisantes : {CHOIX_INSUFFISANT.get(r['si_reserves_insuffisantes'])}. "
                                      "Effet à la prochaine vente.")
    except ValueError as e:
        messages.error(request, f"Paramètres invalides : {e}")
    except api_client.ApiError as e:
        messages.error(request, str(e))
    page = "equilibrage" if request.POST.get("suite") == "equilibrage" else "journal"
    return redirect(f"/{page}/?symbol={symbol}")


def taux_pour(tranches, benef):
    """Taux d'un barème de l'API pour un bénéfice donné."""
    for t in tranches:
        if t["jusqua"] is None or benef < t["jusqua"]:
            return t["taux"]
    return None


def bareme_reinjection():
    """Barèmes local et UP fusionnés en tranches de gain : [{"de", "a", "local", "up"}]."""
    b = api_client.get("/reinjection")
    seuils = sorted({t["jusqua"] for t in b["local"] + b["up"] if t["jusqua"] is not None})
    bornes = [None] + seuils + [None]
    lignes = []
    for de, a in zip(bornes, bornes[1:]):
        point = de if de is not None else a - 1  # un gain représentatif de la tranche
        lignes.append({"de": de, "a": a, "local": taux_pour(b["local"], point), "up": taux_pour(b["up"], point)})
    return lignes


@login_required
def logs(request):
    """Journal du bot, filtrable par type, stratégie et nombre de lignes."""
    filtres = {
        "type": request.GET.get("type", "ERREUR"),
        "symbol": request.GET.get("symbol", ""),
        "limit": request.GET.get("limit", "100"),
    }
    if filtres["type"] not in ("ERREUR", "DEBUG"):
        filtres["type"] = "ERREUR"
    if filtres["limit"] not in ("50", "100", "500", "1000"):
        filtres["limit"] = "100"
    contexte = {"erreur": None, "lignes": [], "filtres": filtres, "symbols": []}
    try:
        contexte["symbols"] = [s["symbol"] for s in api_client.get("/strategies")]
        lignes = api_client.get("/logs", **filtres)
        for l in lignes:
            l["date_dt"] = parse_date(l["date"])
        contexte["lignes"] = lignes
    except api_client.ApiError as e:
        contexte["erreur"] = str(e)
    return render(request, "dashboard/logs.html", contexte)


@login_required
@require_POST
def piloter_bot(request, action):
    """Arrête ou démarre le bot (service krypto-bot) via l'API, puis revient à la page d'origine."""
    try:
        if action == "arreter":
            api_client.post("/bot/arreter")
            messages.success(request, "Arrêt demandé : le bot termine la stratégie en cours puis s'arrête (jusqu'à 2 min).")
        else:
            api_client.post("/bot/demarrer")
            messages.success(request, "Démarrage demandé : la pastille passe au vert au premier battement.")
    except api_client.ApiError as e:
        messages.error(request, str(e))
    suite = request.POST.get("suite", "")
    if not url_has_allowed_host_and_scheme(suite, allowed_hosts={request.get_host()}):
        suite = "/"
    return redirect(suite)
