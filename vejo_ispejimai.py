#!/usr/bin/env python3
"""
Vėjo (Boforto) įspėjimų generatorius: vidutinis vėjas arba gūsiai (WIND_TYPE).

Kas daroma:
  1. Kiekvienas regionas (Anglija, Škotija, Velsas, Airija, Ispanija, Prancūzija,
     Vokietija, Nyderlandai, Belgija, Liuksemburgas, Šveicarija, Austrija, Danija,
     Lenkija, Lietuva, Lamanšo sąsiauris,
     Italija) padengiamas tankiu taškų tinkleliu
     (numatyta kas 0,5°, apie 40–55 km), pridedami ir pavadinti miestai / uostai.
  2. Iš Open-Meteo API paimama valandinė vėjo GŪSIŲ prognozė (m/s).
  3. m/s perskaičiuojami į Boforto balus.
  4. Laikotarpis visada: šiandien 08:00 – rytoj 13:00 (LT laiku).
  5. Kiekvienam regionui randami laikotarpiai „nuo – iki“, kai gūsiai >= MIN_BFT,
     ir konkrečios vietos (artimiausias miestas prie kiekvieno pavojingo langelio).
  6. Išsaugoma:
       output/vejo_ispejimai.txt   - tekstas laiškui
       output/vejo_ispejimai.html  - lentelė laiško turiniui (Power Automate)
       output/vejo_laiskas.json    - paruoštas laiškas su žemėlapiu tekste (Power Automate)
       output/vejo_zemelapis.png   - žemėlapis: nuspalvintos zonos, kur gūsiai >= MIN_BFT,
                                     ir užrašyti artimiausi miestai

Paleidimas:
    python vejo_ispejimai.py                    # šiandien 08:00 – rytoj 13:00
    python vejo_ispejimai.py --date 2026-11-16  # kitai datai
    python vejo_ispejimai.py --lang en          # tekstas angliškai
    python vejo_ispejimai.py --demo             # bandomieji duomenys be orų API

Reikia: pip install requests pandas numpy matplotlib
"""

import argparse
import datetime as dt
import base64
import html
import json
import math
import os
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import matplotlib.patheffects as pe  # noqa: E402
from matplotlib.path import Path as MplPath  # noqa: E402
from matplotlib.patches import Polygon, Patch, Rectangle  # noqa: E402

# =====================================================================
# NUSTATYMAI — keiskite čia
# =====================================================================
WIND_TYPE = "gusts"         # "wind" = vidutinis vėjo greitis, "gusts" = vėjo gūsiai
MIN_BFT = 9                 # įspėjimas, kai vėjas >= šio balo (9 Bft = nuo 20,8 m/s)
DANGER_BFT = 10             # nuo šio balo – „Pavojinga“ (raudona), žemiau – „Dėmesio“ (oranžinė)
WINDOW_START_HOUR = 8       # rytinės ataskaitos pradžia: šiandien 08:00
PM_START_HOUR = 14          # popietinės ataskaitos pradžia: šiandien 14:00
PM_FROM_HOUR = 11           # jei skriptas paleistas nuo 11:00 LT – formuojama popietinė ataskaita
WINDOW_END_HOUR = 13        # ataskaitos pabaiga: rytoj 13:00
FRIDAY_UNTIL_MONDAY = True  # penktadienį: nuo penktadienio 08:00 iki pirmadienio 13:00
# Kiek dienų parsisiųsti nustatoma automatiškai: 3 dienos, penktadienį 5.
TIMEZONE = "Europe/Vilnius" # kokiu laiku rodyti valandas
TZ_LABEL = {"lt": "LT laiku", "en": "Lithuanian time"}
GRID_STEP = 0.5             # tinklelio žingsnis laipsniais (0.25 = tiksliau, bet 4x daugiau taškų)
MERGE_GAP_HOURS = 2         # pertraukas iki tiek valandų sujungti į vieną laikotarpį
MAX_PLACES_TEXT = 6         # kiek vietų išvardinti tekste vienam laikotarpiui
MAX_LABELS_MAP = 2          # kiek vietų užrašyti žemėlapyje vienam regionui
DATA_SOURCE = "dwd"         # "dwd" = tiesiai iš Vokietijos orų tarnybos (ICON-EU), "open-meteo"
MODEL = "icon_eu"           # tik Open-Meteo: pvz. "icon_eu", "icon_seamless", "ecmwf_ifs025"
API_KEY = os.environ.get("OPEN_METEO_API_KEY", "")  # komercinis raktas (jei turite)
# Kur saugoti rezultatus. GitHub Actions naudoja aplanką "output" šalia skripto.
OUTPUT_DIR = Path(os.environ.get("VEJO_OUTPUT_DIR",
                                 Path(__file__).resolve().parent / "output"))

# Laiškas su žemėlapiu tekste (per Power Automate „Send an HTTP request“).
# Gavėjus įrašykite čia; jei sąrašas tuščias, vejo_laiskas.json nekuriamas.
EMAIL_TO = [
    # "logistika@imone.lt",
]
EMAIL_BCC = []              # pvz. vairuotojų adresai, kad nesimatytų vieni kitiems
EMAIL_SUBJECT = ({"lt": "Vėjo įspėjimai", "en": "Wind warnings"} if WIND_TYPE == "wind"
                 else {"lt": "Vėjo gūsių įspėjimai", "en": "Wind gust warnings"})

MAP_EXTENT = (-11.5, 27.5, 35.5, 59.5)  # ilguma min, max, platuma min, max

GEOJSON_URL = ("https://raw.githubusercontent.com/nvkelso/natural-earth-vector/"
               "master/geojson/ne_50m_admin_0_map_units.geojson")
GEOJSON_CACHE = Path(__file__).resolve().parent / "ne_50m_admin_0_map_units.geojson"

# Boforto skalės ribos m/s (balo apatinė riba): 1 Bft nuo 0,3 ... 12 Bft nuo 32,7
BFT_LIMITS = [0.3, 1.6, 3.4, 5.5, 8.0, 10.8, 13.9, 17.2, 20.8, 24.5, 28.5, 32.7]

# =====================================================================
# REGIONAI IR TAŠKAI (pavadinimas, platuma, ilguma)
# Taškus galima laisvai pridėti / išimti — pvz. jūsų maršrutų vietas.
# "match" — kurios Natural Earth teritorijos nuspalvinamos žemėlapyje.
# "label" — kur žemėlapyje dėti regiono užrašą (ilguma, platuma).
# =====================================================================
REGIONS = {
    "scotland": {
        "lt": "Škotija", "en": "Scotland",
        "match": [("GEOUNIT", "Scotland")],
        "label": (-14.6, 58.3),
        "points": [
            ("Edinburgas", 55.95, -3.19), ("Glazgas", 55.86, -4.25),
            ("M74 Beattock", 55.30, -3.47), ("Perth", 56.40, -3.43),
            ("Dundee", 56.46, -2.97), ("Aberdynas", 57.15, -2.09),
            ("Invernesas", 57.48, -4.22), ("A9 Drumochter", 56.85, -4.22),
            ("Fort William", 56.82, -5.11), ("Thurso", 58.59, -3.52),
            ("Cairnryan", 54.97, -5.02), ("Ullapool", 57.90, -5.16),
        ],
    },
    "england": {
        "lt": "Anglija", "en": "England",
        "match": [("GEOUNIT", "England")],
        "label": (1.2, 56.6),
        "points": [
            ("Kornvalis", 50.26, -5.05), ("Exeter", 50.72, -3.53),
            ("Portsmutas", 50.80, -1.09), ("Doveris", 51.13, 1.31),
            ("Londonas", 51.51, -0.13), ("Norwich", 52.63, 1.30),
            ("Birmingamas", 52.49, -1.89), ("Liverpulis", 53.41, -2.98),
            ("Lidsas", 53.80, -1.55), ("Hullas", 53.74, -0.33),
            ("M6 Shap", 54.53, -2.68), ("Niukaslas", 54.98, -1.62),
            ("Teesside", 54.58, -1.23),
        ],
    },
    "wales": {
        "lt": "Velsas", "en": "Wales",
        "match": [("GEOUNIT", "Wales")],
        "label": (-14.6, 50.2),
        "points": [
            ("Kardifas", 51.48, -3.18), ("Svonsis", 51.62, -3.94),
            ("Pembroke", 51.69, -4.94), ("Fishguard", 52.00, -4.98),
            ("Aberystwyth", 52.41, -4.08), ("Holyhead", 53.31, -4.63),
            ("A55 Deeside", 53.22, -3.05),
        ],
    },
    "ireland": {
        "lt": "Airija", "en": "Ireland",
        "match": [("ADMIN", "Ireland"), ("GEOUNIT", "Northern Ireland")],
        "label": (-14.6, 54.3),
        "points": [
            ("Dublinas", 53.35, -6.26), ("Rosslare", 52.25, -6.34),
            ("Korkas", 51.90, -8.47), ("Limerikas", 52.66, -8.63),
            ("Golvėjus", 53.27, -9.05), ("Sligo", 54.27, -8.47),
            ("Tralee", 52.27, -9.70), ("Atlonas", 53.42, -7.94),
            ("Belfastas", 54.60, -5.93), ("Derry", 55.00, -7.31),
        ],
    },
    "spain": {
        "lt": "Ispanija", "en": "Spain",
        "match": [("ADMIN", "Spain")],
        "label": (-14.6, 41.2),
        "points": [
            ("Bilbao", 43.26, -2.93), ("Santanderis", 43.46, -3.80),
            ("A Coruña", 43.37, -8.40), ("Vigo", 42.24, -8.72),
            ("Burgosas", 42.34, -3.70), ("Madridas", 40.42, -3.70),
            ("Saragosa", 41.65, -0.88), ("Lleida", 41.62, 0.62),
            ("Barselona", 41.39, 2.17), ("Valensija", 39.47, -0.38),
            ("Mursija", 37.98, -1.13), ("Almerija", 36.84, -2.46),
            ("Sevilija", 37.39, -5.98), ("Alchesirasas", 36.13, -5.45),
        ],
    },
    "france": {
        "lt": "Prancūzija", "en": "France",
        "match": [("ADMIN", "France")],
        "label": (-14.6, 46.6),
        "points": [
            ("Kalė", 50.95, 1.85), ("Lilis", 50.63, 3.06),
            ("Ruanas", 49.44, 1.10), ("Kanas", 49.18, -0.37),
            ("Brestas", 48.39, -4.49), ("Renas", 48.11, -1.68),
            ("Nantas", 47.22, -1.55), ("Paryžius", 48.86, 2.35),
            ("Reimsas", 49.26, 4.03), ("Strasbūras", 48.58, 7.75),
            ("Dižonas", 47.32, 5.04), ("Limožas", 45.83, 1.26),
            ("Bordo", 44.84, -0.58), ("Tulūza", 43.60, 1.44),
            ("Perpinjanas", 42.70, 2.90), ("Narbona", 43.18, 3.00),
            ("Monteliamaras (Ronos sl.)", 44.56, 4.75), ("Lionas", 45.76, 4.84),
            ("Marselis", 43.30, 5.37), ("Klermonas", 45.78, 3.08),
        ],
    },
    "netherlands": {
        "lt": "Nyderlandai", "en": "Netherlands",
        "match": [("ADMIN", "Netherlands")],
        "label": (3.6, 54.9),
        "points": [
            ("Amsterdamas", 52.37, 4.90), ("Roterdamas", 51.92, 4.48),
            ("Den Helderis", 52.96, 4.76), ("Afsluitdijk", 53.00, 5.10),
            ("Groningenas", 53.22, 6.57), ("Eindhovenas", 51.44, 5.48),
        ],
    },
    "belgium": {
        "lt": "Belgija", "en": "Belgium",
        "match": [("ADMIN", "Belgium")],
        "label": (-5.6, 49.2),
        "points": [
            ("Zeebrugge", 51.33, 3.20), ("Ostendė", 51.22, 2.92),
            ("Antverpenas", 51.22, 4.40), ("Briuselis", 50.85, 4.35),
            ("Lježas", 50.63, 5.57),
        ],
    },
    "luxembourg": {
        "lt": "Liuksemburgas", "en": "Luxembourg",
        "match": [("ADMIN", "Luxembourg")],
        "label": (15.6, 52.8),
        "points": [
            ("Liuksemburgas (m.)", 49.61, 6.13), ("Etelbriukas", 49.85, 6.10),
            ("Klervo", 50.05, 6.03), ("Eš prie Alzeto", 49.50, 5.98),
            ("Grevenmacheris", 49.68, 6.44),
        ],
    },
    "germany": {
        "lt": "Vokietija", "en": "Germany",
        "match": [("ADMIN", "Germany")],
        "label": (13.2, 56.2),
        "points": [
            ("Kylis", 54.32, 10.13), ("Rostokas", 54.09, 12.10),
            ("Hamburgas", 53.55, 10.00), ("Brėmenas", 53.08, 8.80),
            ("Berlynas", 52.52, 13.40), ("Hanoveris", 52.37, 9.73),
            ("Dortmundas", 51.51, 7.47), ("Kelnas", 50.94, 6.96),
            ("Kaselis", 51.31, 9.48), ("Leipcigas", 51.34, 12.37),
            ("Drezdenas", 51.05, 13.74), ("Frankfurtas", 50.11, 8.68),
            ("Niurnbergas", 49.45, 11.08), ("Štutgartas", 48.78, 9.18),
            ("Freiburgas", 47.99, 7.85), ("Miunchenas", 48.14, 11.58),
        ],
    },
    "austria": {
        "lt": "Austrija", "en": "Austria",
        "match": [("ADMIN", "Austria")],
        "label": (15.2, 50.7),
        "points": [
            ("Viena", 48.21, 16.37), ("Sankt Pöltenas", 48.20, 15.62),
            ("Lincas", 48.31, 14.29), ("Zalcburgas", 47.80, 13.04),
            ("Insbrukas", 47.27, 11.39), ("Brenerio p.", 47.00, 11.50),
            ("Bregencas", 47.50, 9.75), ("Gracas", 47.07, 15.44),
            ("Klagenfurtas", 46.62, 14.31), ("Filachas", 46.61, 13.85),
        ],
    },
    "switzerland": {
        "lt": "Šveicarija", "en": "Switzerland",
        "match": [("ADMIN", "Switzerland")],
        "label": (4.6, 41.4),
        "points": [
            ("Bazelis", 47.56, 7.59), ("Ciurichas", 47.37, 8.54),
            ("Bernas", 46.95, 7.45), ("Liucerna", 47.05, 8.31),
            ("Ženeva", 46.20, 6.14), ("Lozana", 46.52, 6.63),
            ("Sankt Galenas", 47.42, 9.37), ("Kuras", 46.85, 9.53),
            ("Lugano", 46.00, 8.95), ("Belincona", 46.19, 9.02),
            ("Airolo (Gotardas)", 46.53, 8.61), ("San Bernardino", 46.46, 9.19),
            ("Martinji", 46.10, 7.07), ("Sionas", 46.23, 7.36),
            ("Oltenas", 47.35, 7.90), ("Vinterturas", 47.50, 8.72),
            ("Nojšatelis", 46.99, 6.93),
        ],
    },
    "italy": {
        "lt": "Italija", "en": "Italy",
        "match": [("ADMIN", "Italy")],
        "label": (17.0, 43.9),
        "points": [
            ("Bolcanas", 46.50, 11.35), ("Milanas", 45.46, 9.19),
            ("Turinas", 45.07, 7.69), ("Verona", 45.44, 10.99),
            ("Triestas", 45.65, 13.78), ("Bolonija", 44.49, 11.34),
            ("Genuja", 44.41, 8.93), ("Florencija", 43.77, 11.25),
            ("Ankona", 43.62, 13.52), ("Roma", 41.90, 12.50),
            ("Fodža", 41.46, 15.54), ("Baris", 41.12, 16.87),
            ("Neapolis", 40.85, 14.27), ("Kaljaris", 39.22, 9.11),
            ("Redžas", 38.10, 15.65), ("Palermas", 38.12, 13.36),
            ("Katanija", 37.50, 15.09),
        ],
    },
    "denmark": {
        "lt": "Danija", "en": "Denmark",
        "match": [("ADMIN", "Denmark")],
        "label": (0, 0),
        "points": [
            ("Kopenhaga", 55.68, 12.57), ("Orhusas", 56.16, 10.20), ("Odensė", 55.40, 10.39),
            ("Olborgas", 57.05, 9.92), ("Esbjergas", 55.48, 8.46), ("Padborgas", 54.83, 9.36),
            ("Didžiojo Belto tiltas", 55.33, 11.03), ("Erėsundo tiltas", 55.57, 12.85),
            ("Frederikshavnas", 57.44, 10.54), ("Hirtshalsas", 57.59, 9.96),
            ("Rodbiu", 54.66, 11.35), ("Vejlė", 55.71, 9.54), ("Holstebras", 56.36, 8.62),
            ("Ronė (Bornholmas)", 55.10, 14.70),
        ],
    },
    "poland": {
        "lt": "Lenkija", "en": "Poland",
        "match": [("ADMIN", "Poland")],
        "label": (0, 0),
        "points": [
            ("Varšuva", 52.23, 21.01), ("Lodzė", 51.76, 19.46), ("Poznanė", 52.41, 16.93),
            ("Vroclavas", 51.11, 17.03), ("Krokuva", 50.06, 19.94), ("Katovicai", 50.26, 19.02),
            ("Gdanskas", 54.35, 18.65), ("Ščecinas", 53.43, 14.55), ("Bydgoščius", 53.12, 18.01),
            ("Torūnė", 53.01, 18.60), ("Olštynas", 53.78, 20.49), ("Balstogė", 53.13, 23.16),
            ("Suvalkai", 54.10, 22.93), ("Liublinas", 51.25, 22.57), ("Žešuvas", 50.04, 22.00),
            ("Kielcai", 50.87, 20.63), ("Opolė", 50.67, 17.93), ("Zielona Gura", 51.94, 15.51),
            ("Svecko", 52.31, 14.58), ("Koszalinas", 54.19, 16.17), ("Gorzovas", 52.73, 15.24),
            ("Čenstachava", 50.81, 19.12), ("Teraspolis", 52.07, 23.62), ("Elkas", 53.83, 22.36),
            ("Slupskas", 54.46, 17.03), ("Legnica", 51.21, 16.16),
        ],
    },
    "lithuania": {
        "lt": "Lietuva", "en": "Lithuania",
        "match": [("ADMIN", "Lithuania")],
        "label": (0, 0),
        "points": [
            ("Vilnius", 54.69, 25.28), ("Kaunas", 54.90, 23.90), ("Klaipėda", 55.71, 21.13),
            ("Šiauliai", 55.93, 23.32), ("Panevėžys", 55.73, 24.36), ("Marijampolė", 54.56, 23.35),
            ("Alytus", 54.40, 24.05), ("Utena", 55.50, 25.60), ("Palanga", 55.92, 21.07),
            ("Kalvarija", 54.41, 23.22), ("Tauragė", 55.25, 22.29), ("Telšiai", 55.98, 22.25),
            ("Mažeikiai", 56.31, 22.33), ("Biržai", 56.20, 24.76), ("Visaginas", 55.60, 26.43),
            ("Neringa (Nida)", 55.30, 21.00),
        ],
    },
    "channel": {
        "lt": "Lamanšas", "en": "English Channel",
        "match": [],
        "label": (0, 0),
        # Jūros zona: Lamanšo sąsiauris nuo Ušanto/Kornvalio iki Doverio sąsiaurio
        "polygon": [(-5.8, 48.4), (-5.8, 50.05), (-4.2, 50.3), (-2.0, 50.55), (-0.5, 50.7),
                    (0.6, 50.8), (1.3, 51.05), (1.7, 51.25), (2.3, 51.2), (1.9, 50.95),
                    (1.55, 50.75), (1.5, 50.2), (0.3, 49.7), (-1.0, 49.35), (-1.35, 49.75),
                    (-1.95, 49.7), (-2.0, 49.1), (-2.3, 48.65), (-3.6, 48.85), (-4.8, 48.35),
                    (-5.8, 48.4)],
        "points": [
            ("Doverio sąsiauris", 51.00, 1.45), ("Doveris–Kalė", 51.05, 1.60),
            ("Bulonė–Folkstonas", 50.85, 1.30), ("Djepas–Nyhavenas", 50.40, 0.60),
            ("Le Havras–Portsmutas", 50.10, -0.60), ("Šerbūras–Pulas", 50.10, -1.70),
            ("Normandijos salos", 49.45, -2.40), ("Roskofas–Plimutas", 49.70, -4.00),
            ("Ušantas", 48.75, -5.30), ("Laimo įlanka", 50.40, -3.00),
        ],
    },
}

# Papildomi miestai — naudojami kaip vietų pavadinimai tekste ir žemėlapyje.
EXTRA_PLACES = {
    "scotland": [("Stirling", 56.12, -3.94), ("Ayr", 55.46, -4.63), ("Oban", 56.41, -5.47),
                 ("Dumfries", 55.07, -3.61), ("Peterhead", 57.51, -1.78)],
    "england": [("Plymutas", 50.37, -4.14), ("Bristolis", 51.45, -2.59), ("Sautamptonas", 50.90, -1.40),
                ("Kembridžas", 52.21, 0.12), ("Notingemas", 52.95, -1.15), ("Mančesteris", 53.48, -2.24),
                ("Jorkas", 53.96, -1.08), ("Karlailas", 54.89, -2.93), ("Felikstou", 51.96, 1.35),
                ("Ipsvičas", 52.06, 1.16), ("Gloucesteris", 51.86, -2.24), ("Lesteris", 52.64, -1.13)],
    "wales": [("Brecon", 51.95, -3.39), ("Newtown", 52.51, -3.31), ("Bangoras", 53.23, -4.13)],
    "ireland": [("Waterfordas", 52.26, -7.11), ("Kilkenis", 52.65, -7.25), ("Donegolas", 54.65, -8.11),
                ("Mayo (Castlebar)", 53.85, -9.30), ("Dundalkas", 54.00, -6.40), ("Clare (Ennis)", 52.84, -8.98)],
    "spain": [("Chichonas", 43.53, -5.66), ("Ovjedas", 43.36, -5.85), ("Leonas", 42.60, -5.57),
              ("Valjadolidas", 41.65, -4.72), ("Salamanka", 40.97, -5.66), ("Kaseresas", 39.47, -6.37),
              ("Badachosas", 38.88, -6.97), ("Kordoba", 37.89, -4.78), ("Granada", 37.18, -3.60),
              ("Malaga", 36.72, -4.42), ("Kadisas", 36.53, -6.29), ("Huelva", 37.26, -6.95),
              ("Albasetė", 38.99, -1.86), ("Teruelis", 40.34, -1.11), ("Taragona", 41.12, 1.25),
              ("La Jonquera", 42.42, 2.87), ("Pamplona", 42.81, -1.64), ("Logronjas", 42.47, -2.45),
              ("Soria", 41.76, -2.47), ("Kuenka", 40.07, -2.14), ("Toledas", 39.86, -4.03),
              ("Siudad Realis", 38.98, -3.93), ("Alikantė", 38.35, -0.48), ("Kasteljonas", 39.99, -0.05),
              ("Lugas", 43.01, -7.56), ("Ourensas", 42.34, -7.86), ("Mérida", 38.92, -6.34),
              ("Chaenas", 37.77, -3.79), ("Gvadalachara", 40.63, -3.17), ("Uesca", 42.14, -0.41)],
    "france": [("Le Havras", 49.49, 0.11), ("Šerbūras", 49.64, -1.62), ("Sen Malo", 48.65, -2.03),
               ("Lorjanas", 47.75, -3.37), ("La Rošelis", 46.16, -1.15), ("Puatjė", 46.58, 0.34),
               ("Turas", 47.39, 0.69), ("Orleanas", 47.90, 1.90), ("Amjenas", 49.89, 2.30),
               ("Mecas", 49.12, 6.18), ("Nansi", 48.69, 6.18), ("Miulūzas", 47.75, 7.34),
               ("Bezansonas", 47.24, 6.02), ("Grenoblis", 45.19, 5.72), ("Valansas", 44.93, 4.89),
               ("Avinjonas", 43.95, 4.81), ("Nica", 43.70, 7.27), ("Tulonas", 43.12, 5.93),
               ("Monpeljė", 43.61, 3.88), ("Karkasonas", 43.21, 2.35), ("Bajona", 43.49, -1.47),
               ("Po", 43.30, -0.37), ("Brivas", 45.16, 1.53), ("Buržas", 47.08, 2.40),
               ("Trua", 48.30, 4.07), ("Bastija (Korsika)", 42.70, 9.45), ("Ajačas (Korsika)", 41.92, 8.74),
               ("Bulonė", 50.73, 1.61), ("Diunkerkas", 51.03, 2.38)],
    "netherlands": [("Utrechtas", 52.09, 5.12), ("Arnhemas", 51.98, 5.91), ("Vlisingenas", 51.44, 3.57),
                    ("Leuvardenas", 53.20, 5.80), ("Venlo", 51.37, 6.17), ("Zvolė", 52.52, 6.08),
                    ("Hagos", 52.07, 4.30), ("Mastrichtas", 50.85, 5.69)],
    "belgium": [("Gentas", 51.05, 3.72), ("Namiūras", 50.47, 4.87), ("Bastonė", 50.00, 5.72),
                ("Šarlerua", 50.41, 4.44), ("Hasseltas", 50.93, 5.34), ("Kortreikas", 50.83, 3.27),
                ("Arlonas", 49.68, 5.82)],
    "germany": [("Flensburgas", 54.79, 9.44), ("Emdenas", 53.37, 7.21), ("Kukshafenas", 53.86, 8.69),
                ("Liubekas", 53.87, 10.69), ("Štralzundas", 54.31, 13.09), ("Osnabriukas", 52.28, 8.05),
                ("Magdeburgas", 52.13, 11.63), ("Erfurtas", 50.98, 11.03), ("Kemnicas", 50.83, 12.92),
                ("Vircburgas", 49.79, 9.95), ("Manheimas", 49.49, 8.47), ("Saarbriukenas", 49.24, 6.99),
                ("Koblencas", 50.36, 7.59), ("Regensburgas", 49.01, 12.10), ("Augsburgas", 48.37, 10.90),
                ("Ulmas", 48.40, 9.99), ("Pasau", 48.57, 13.43), ("Fiusenas", 47.57, 10.70),
                ("Getingenas", 51.54, 9.93), ("Frankfurtas prie Oderio", 52.34, 14.55)],
    "austria": [("Welsas", 48.16, 14.03), ("Kufšteinas", 47.58, 12.17), ("Landekas", 47.14, 10.57),
                ("Lincas–Amstetenas", 48.12, 14.87), ("Viener Noištatas", 47.81, 16.25),
                ("Liencas", 46.83, 12.77), ("Leobenas", 47.38, 15.09)],
    "italy": [("Aosta", 45.74, 7.32), ("Komas", 45.81, 9.09), ("Bergamas", 45.70, 9.67),
              ("Brešija", 45.54, 10.21), ("Trentas", 46.07, 11.12), ("Padova", 45.41, 11.88),
              ("Venecija", 45.44, 12.32), ("Udinė", 46.06, 13.24), ("Parma", 44.80, 10.33),
              ("Pjačenca", 45.05, 9.69), ("Ravena", 44.42, 12.20), ("Riminis", 44.06, 12.57),
              ("La Specija", 44.10, 9.82), ("Livornas", 43.55, 10.31), ("Peskara", 42.46, 14.21),
              ("Perudža", 43.11, 12.39), ("Čivitavekija", 42.09, 11.80), ("Salernas", 40.68, 14.77),
              ("Taranas", 40.46, 17.25), ("Brindizis", 40.63, 17.94), ("Kozenca", 39.30, 16.25),
              ("Mesina", 38.19, 15.55), ("Trapanis", 38.02, 12.51), ("Sasaris", 40.73, 8.56),
              ("Olbija", 40.92, 9.50), ("Kunėjus", 44.38, 7.54), ("Alesandrija", 44.91, 8.61)],
}
for _rk, _extra in EXTRA_PLACES.items():
    REGIONS[_rk]["points"].extend(_extra)

# Spalvos pagal balą
LEVEL_COLORS = {"attention": "#f76707", "danger": "#d9282f"}
BFT_COLORS = {8: "#ffc61a", 9: "#f76707", 10: "#d9282f", 11: "#7a1020"}  # 11 = 11 ir daugiau
REGION_FILL = "#fbfaf6"   # stebimų šalių fonas
OTHER_LAND = "#e2e2e2"
SEA = "#dfeaf3"

TEXT = {
    "lt": {
        "gusts": "gūsiai", "up_to": "iki",
        "title": "Vėjo gūsių įspėjimai ≥{bft} Bft",
        "period": "Laikotarpis",
        "no_warn": "Be įspėjimų",
        "none_at_all": "Laikotarpiu vėjo gūsiai nesieks {bft} Bft nė viename regione.",
        "now": "prasideda anksčiau", "later": "tęsiasi ir vėliau",
        "region": "Regionas", "max": "Gūsiai", "when": "Laikotarpis", "places": "Vietos",
        "source": "Duomenys: {model}. Sienos: Natural Earth. Sugeneruota {ts}.",
        "legend_quiet": "< {bft} Bft",
        "hour": "val.",
    },
    "en": {
        "gusts": "gusts", "up_to": "up to",
        "title": "Wind gust warnings ≥{bft} Bft",
        "period": "Period",
        "no_warn": "No warnings",
        "none_at_all": "Wind gusts will not reach {bft} Bft in any region during this period.",
        "now": "starts earlier", "later": "continues after",
        "region": "Region", "max": "Gusts", "when": "Period", "places": "Places",
        "source": "Data: {model}. Borders: Natural Earth. Generated {ts}.",
        "legend_quiet": "< {bft} Bft",
        "hour": "h",
    },
}

if WIND_TYPE == "wind":     # vidutinio vėjo variantas – kiti užrašai
    TEXT["lt"].update({"gusts": "vėjas", "title": "Vėjo įspėjimai ≥{bft} Bft",
                       "none_at_all": "Laikotarpiu vėjas nesieks {bft} Bft nė viename regione.",
                       "max": "Vėjas"})
    TEXT["en"].update({"gusts": "wind", "title": "Wind warnings ≥{bft} Bft",
                       "none_at_all": "Wind will not reach {bft} Bft in any region during this period.",
                       "max": "Wind"})


# =====================================================================
# Žemėlapio sienos ir taškų tinklelis
# =====================================================================
def load_geojson(path_arg=None):
    path = Path(path_arg) if path_arg else GEOJSON_CACHE
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    if path_arg:
        print(f"! Nerastas {path}", file=sys.stderr)
        return None
    try:
        r = requests.get(GEOJSON_URL, timeout=90)
        r.raise_for_status()
        GEOJSON_CACHE.write_bytes(r.content)
        return r.json()
    except Exception as ex:  # noqa: BLE001
        print(f"! Nepavyko atsisiųsti sienų žemėlapio ({ex}).\n"
              f"  Bus naudojami tik pavadinti miestai, be tinklelio.", file=sys.stderr)
        return None


def feature_region(props):
    for rk, reg in REGIONS.items():
        for field, val in reg["match"]:
            if props.get(field) == val or props.get(field.lower()) == val:
                return rk
    return None


def exterior_rings(geom):
    if not geom:
        return []
    if geom["type"] == "Polygon":
        return [geom["coordinates"][0]]
    if geom["type"] == "MultiPolygon":
        return [poly[0] for poly in geom["coordinates"]]
    return []


def region_rings(geo):
    """{region: [ring, ...]} tik žemėlapio ribose esantiems poligonams."""
    out = {rk: [] for rk in REGIONS}
    for rk, reg in REGIONS.items():          # jūros zonos (pvz. Lamanšas) – savo kontūras
        if reg.get("polygon"):
            out[rk].append([list(c) for c in reg["polygon"]])
    if not geo:
        return out
    x0, x1, y0, y1 = MAP_EXTENT
    for f in geo["features"]:
        rk = feature_region(f.get("properties", {}))
        if not rk:
            continue
        for ring in exterior_rings(f.get("geometry")):
            xs = [c[0] for c in ring]
            ys = [c[1] for c in ring]
            if max(xs) < x0 or min(xs) > x1 or max(ys) < y0 or min(ys) > y1:
                continue
            out[rk].append(ring)
    return out


def km(lat1, lon1, lat2, lon2):
    """Apytikslis atstumas km."""
    dx = (lon2 - lon1) * 111.32 * math.cos(math.radians((lat1 + lat2) / 2))
    dy = (lat2 - lat1) * 110.57
    return math.hypot(dx, dy)


def build_points(rings):
    pts = _build_points(rings)
    for rk in REGIONS:
        rp = [p for p in pts if p["region"] == rk and p["name"] is None] or \
             [p for p in pts if p["region"] == rk]
        lats = [p["lat"] for p in rp]
        lons = [p["lon"] for p in rp]
        REGION_BBOX[rk] = (min(lats), max(lats), min(lons), max(lons))
    return pts


def _build_points(rings):
    """
    Grąžina taškų sąrašą: dict(id, region, lat, lon, name, place).
    name  – miesto pavadinimas (pavadintiems taškams) arba None (tinklelio taškams)
    place – artimiausias to paties regiono miestas (naudojamas tekste ir žemėlapyje)
    """
    pts = []
    for rk, reg in REGIONS.items():
        named = reg["points"]
        for name, lat, lon in named:
            pts.append({"id": f"{rk}:{name}", "region": rk, "lat": lat, "lon": lon,
                        "name": name, "place": name})
        paths = [MplPath(np.array(r)) for r in rings.get(rk, [])]
        if not paths:
            continue
        allx = [c[0] for r in rings[rk] for c in r]
        ally = [c[1] for r in rings[rk] for c in r]
        x0 = math.floor(max(min(allx), MAP_EXTENT[0]) / GRID_STEP) * GRID_STEP + GRID_STEP / 2
        y0 = math.floor(max(min(ally), MAP_EXTENT[2]) / GRID_STEP) * GRID_STEP + GRID_STEP / 2
        x1 = min(max(allx), MAP_EXTENT[1])
        y1 = min(max(ally), MAP_EXTENT[3])
        for lat in np.arange(y0, y1 + 1e-9, GRID_STEP):
            for lon in np.arange(x0, x1 + 1e-9, GRID_STEP):
                if any(p.contains_point((lon, lat)) for p in paths):
                    nearest = min(named, key=lambda n: km(lat, lon, n[1], n[2]))[0]
                    pts.append({"id": f"{rk}:g{lat:.2f},{lon:.2f}", "region": rk,
                                "lat": round(float(lat), 3), "lon": round(float(lon), 3),
                                "name": None, "place": nearest})
    return pts


# =====================================================================
# Duomenų gavimas
# =====================================================================
RETRY_WAITS = [20, 60, 120]   # sekundės tarp pakartotinių bandymų
SOURCE_DESC = ""            # užpildoma paleidus (rodoma žemėlapio ir laiško apačioje)
MAX_MISSING_SHARE = 0.25      # jei negauta daugiau kaip 25 % taškų – ataskaita nedaroma


def _get_with_retry(url, params, label=""):
    """
    Užklausa su pakartojimais: jei Open-Meteo laikinai nepasiekiamas (timeout, ryšio klaida,
    5xx ar 429), palaukiama ir bandoma dar kartą. Tik po visų nesėkmių metama klaida.
    """
    last_err = None
    for attempt in range(len(RETRY_WAITS) + 1):
        try:
            r = requests.get(url, params=params, timeout=(20, 90))  # 20 s prisijungti, 90 s atsakymui
            if r.status_code == 429 or r.status_code >= 500:
                last_err = f"HTTP {r.status_code}"
            else:
                r.raise_for_status()
                return r.json()
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as ex:
            last_err = type(ex).__name__
        if attempt < len(RETRY_WAITS):
            wait = RETRY_WAITS[attempt]
            print(f"! Open-Meteo ({label}): {last_err}. Bandau dar kartą po {wait} s...",
                  file=sys.stderr, flush=True)
            time.sleep(wait)
    raise RuntimeError(f"Open-Meteo nepasiekiamas po {len(RETRY_WAITS) + 1} bandymų ({label}): {last_err}")


OM_VAR = "wind_speed_10m" if WIND_TYPE == "wind" else "wind_gusts_10m"


def fetch_open_meteo(points, forecast_days, chunk=25):
    """Grąžina DataFrame (laikas × taško id): vėjo gūsiai, m/s."""
    base = ("https://customer-api.open-meteo.com/v1/forecast" if API_KEY
            else "https://api.open-meteo.com/v1/forecast")
    cols = {}
    missing = []
    failed_in_row = 0
    for i in range(0, len(points), chunk):
        part = points[i:i + chunk]
        params = {
            "latitude": ",".join(f"{p['lat']:.3f}" for p in part),
            "longitude": ",".join(f"{p['lon']:.3f}" for p in part),
            "hourly": OM_VAR,
            "wind_speed_unit": "ms",
            "timezone": TIMEZONE,
            "forecast_days": forecast_days,
            "models": MODEL,
        }
        if API_KEY:
            params["apikey"] = API_KEY
        try:
            data = _get_with_retry(base, params, label=f"taškai {i + 1}–{i + len(part)}")
            failed_in_row = 0
        except RuntimeError as ex:
            # Vienos dalies nepavyko gauti – tęsiama su kitomis, trūkstami taškai praleidžiami
            print(f"! {ex}. Šie taškai praleidžiami.", file=sys.stderr, flush=True)
            missing.extend(p["id"] for p in part)
            failed_in_row += 1
            if failed_in_row >= 3:
                raise RuntimeError("Open-Meteo neatsako 3 kartus iš eilės – nutraukiama.") from ex
            continue
        if isinstance(data, dict):
            data = [data]
        for p, d in zip(part, data):
            idx = pd.to_datetime(d["hourly"]["time"])
            cols[p["id"]] = pd.Series(d["hourly"][OM_VAR], index=idx, dtype=float)
        # Nemokama versija: ne daugiau 600 taškų per minutę -> ~550 per minutę su atsarga.
        if not API_KEY and i + chunk < len(points):
            time.sleep(chunk * 60 / 550)
    if len(missing) > MAX_MISSING_SHARE * len(points):
        raise RuntimeError(f"Negauta {len(missing)} iš {len(points)} taškų – ataskaita nedaroma.")
    df = pd.DataFrame(cols)
    df.attrs["missing"] = len(missing)
    return df


# =====================================================================
# DWD ICON-EU (Vokietijos orų tarnybos atviri duomenys)
# =====================================================================
DWD_BASE = "https://opendata.dwd.de/weather/nwp/icon-eu/grib/{hh:02d}/{var}/"
DWD_FILE = "icon-eu_europe_regular-lat-lon_single-level_{run:%Y%m%d%H}_{step:03d}_{VAR}.grib2.bz2"
# Gūsiai: VMAX_10M (maks. per valandą). Vėjas: U_10M ir V_10M komponentės -> greitis = √(u² + v²)
DWD_VARS = ["u_10m", "v_10m"] if WIND_TYPE == "wind" else ["vmax_10m"]
DWD_MAX_HOURLY_STEP = 78     # iki +78 h kas valandą, toliau kas 3 h (iki +120 h)
DWD_MAX_STEP = 120
DWD_WORKERS = 8              # kiek failų siųstis vienu metu


class DwdMissing(Exception):
    """Failo serveryje nėra (pvz. modelio paleidimas dar neparuoštas)."""


def _g2_int(b, signed=False):
    """GRIB2 sveikasis skaičius (big-endian). Neigiami – su ženklo bitu, ne „two's complement“."""
    v = int.from_bytes(b, "big")
    if signed:
        top = 1 << (8 * len(b) - 1)
        if v & top:
            v = -(v & (top - 1))
    return v


def decode_grib2(raw):
    """
    Minimalus GRIB2 skaitytuvas: reguliarus platumos/ilgumos tinklelis (3.0)
    ir paprastas pakavimas (5.0) – būtent toks DWD ICON-EU formatas.
    Grąžina (reikšmės[Nj, Ni], lat0, dlat, lon0, dlon).
    Jei failas kitokio formato – bandoma per eccodes (jei įdiegta).
    """
    import struct
    if raw[:4] != b"GRIB" or raw[7] != 2:
        raise ValueError("Ne GRIB2 failas")
    pos = 16
    grid = pack = bitmap = data = None
    n_points = None
    while pos < len(raw) - 4:
        if raw[pos:pos + 4] == b"7777":
            break
        length = _g2_int(raw[pos:pos + 4])
        num = raw[pos + 4]
        sec = raw[pos:pos + length]
        if num == 3:
            tmpl = _g2_int(sec[12:14])
            if tmpl != 0:
                return _decode_with_eccodes(raw)
            ni, nj = _g2_int(sec[30:34]), _g2_int(sec[34:38])
            la1 = _g2_int(sec[46:50], True) / 1e6
            lo1 = _g2_int(sec[50:54], True) / 1e6
            la2 = _g2_int(sec[55:59], True) / 1e6
            lo2 = _g2_int(sec[59:63], True) / 1e6
            di, dj = _g2_int(sec[63:67]) / 1e6, _g2_int(sec[67:71]) / 1e6
            scan = sec[71]
            grid = (ni, nj, la1, lo1, la2, lo2, di, dj, scan)
        elif num == 5:
            n_points = _g2_int(sec[5:9])
            tmpl = _g2_int(sec[9:11])
            if tmpl != 0:
                return _decode_with_eccodes(raw)
            ref = struct.unpack(">f", sec[11:15])[0]
            e = _g2_int(sec[15:17], True)
            d = _g2_int(sec[17:19], True)
            nbits = sec[19]
            pack = (ref, e, d, nbits)
        elif num == 6:
            if sec[5] == 0:
                bitmap = np.unpackbits(np.frombuffer(sec[6:], dtype=np.uint8))
            elif sec[5] != 255:
                return _decode_with_eccodes(raw)
        elif num == 7:
            data = sec[5:]
        pos += length
    if grid is None or pack is None or data is None:
        raise ValueError("Nepilnas GRIB2 failas")

    ni, nj, la1, lo1, la2, lo2, di, dj, scan = grid
    ref, e, d, nbits = pack
    if nbits == 0:
        vals = np.full(n_points, ref, dtype=np.float64)
    else:
        if nbits in (8, 16, 32):
            x = np.frombuffer(data, dtype=f">u{nbits // 8}", count=n_points).astype(np.float64)
        else:
            bits = np.unpackbits(np.frombuffer(data, dtype=np.uint8))[: n_points * nbits]
            bits = bits.reshape(n_points, nbits).astype(np.uint64)
            x = (bits << np.arange(nbits - 1, -1, -1, dtype=np.uint64)).sum(axis=1).astype(np.float64)
        vals = (ref + x * 2.0 ** e) / 10.0 ** d
    total = ni * nj
    if bitmap is not None:
        full = np.full(total, np.nan)
        full[bitmap[:total].astype(bool)] = vals
        vals = full
    if scan & 0x20:            # stulpeliai (j kryptimi) eina iš eilės
        arr = vals[:total].reshape(ni, nj).T
    else:
        arr = vals[:total].reshape(nj, ni)
    dlat = dj if scan & 0x40 else -dj
    dlon = -di if scan & 0x80 else di
    return arr, la1, dlat, lo1, dlon


def _decode_with_eccodes(raw):
    try:
        import eccodes
    except ImportError as ex:
        raise RuntimeError("DWD failams skaityti reikia bibliotekos eccodes. "
                           "Anaconda/Spyder: conda install -c conda-forge python-eccodes; "
                           "kitur: pip install eccodes") from ex
    gid = eccodes.codes_new_from_message(raw)
    try:
        ni, nj = eccodes.codes_get(gid, "Ni"), eccodes.codes_get(gid, "Nj")
        vals = eccodes.codes_get_values(gid)
        la1 = eccodes.codes_get(gid, "latitudeOfFirstGridPointInDegrees")
        lo1 = eccodes.codes_get(gid, "longitudeOfFirstGridPointInDegrees")
        dj = eccodes.codes_get(gid, "jDirectionIncrementInDegrees")
        di = eccodes.codes_get(gid, "iDirectionIncrementInDegrees")
        jpos = eccodes.codes_get(gid, "jScansPositively")
        ineg = eccodes.codes_get(gid, "iScansNegatively")
    finally:
        eccodes.codes_release(gid)
    return (np.asarray(vals).reshape(nj, ni), la1, dj if jpos else -dj, lo1, -di if ineg else di)


def _dwd_download(url):
    """Parsisiunčia ir išskleidžia vieną .bz2 failą (su pakartojimais)."""
    import bz2
    last = None
    for attempt, wait in enumerate([0] + RETRY_WAITS):
        if wait:
            time.sleep(wait)
        try:
            r = requests.get(url, timeout=(20, 120))
            if r.status_code == 404:
                raise DwdMissing(url)
            if r.status_code >= 500 or r.status_code == 429:
                last = f"HTTP {r.status_code}"
                continue
            r.raise_for_status()
            return bz2.decompress(r.content)
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as ex:
            last = type(ex).__name__
        print(f"! DWD: {last}. Bandau dar kartą...", file=sys.stderr, flush=True)
    raise RuntimeError(f"DWD nepasiekiamas: {last} ({url})")


def _dwd_step_for(hours_after_run):
    """Kuris prognozės žingsnis (failas) dengia valandą, besibaigiančią po N h nuo paleidimo."""
    if hours_after_run <= DWD_MAX_HOURLY_STEP:
        return hours_after_run
    return int(math.ceil(hours_after_run / 3) * 3)


def fetch_dwd(points, t_need_from, t_need_to):
    """
    Grąžina DataFrame (vietinis laikas × taško id): vėjo greitis arba gūsiai (m/s), pagal WIND_TYPE.
    Naudojamas naujausias ICON-EU paleidimas (00/06/12/18 UTC), kuris prasidėjo
    ne vėliau kaip valanda prieš reikalingą laikotarpį ir jau yra serveryje.
    """
    from concurrent.futures import ThreadPoolExecutor
    tz = ZoneInfo(TIMEZONE)
    utc = ZoneInfo("UTC")
    need_from = pd.Timestamp(t_need_from).tz_localize(tz).tz_convert(utc)
    need_to = pd.Timestamp(t_need_to).tz_localize(tz).tz_convert(utc)
    hours = pd.date_range(need_from, need_to, freq="h")

    now = pd.Timestamp.now(tz=utc)
    latest = min(now, need_from - pd.Timedelta(hours=1)).floor("6h")
    for k in range(5):
        run = latest - pd.Timedelta(hours=6 * k)
        offsets = [int((h - run) / pd.Timedelta(hours=1)) for h in hours]
        if max(offsets) > DWD_MAX_STEP:
            continue
        steps = sorted({_dwd_step_for(o) for o in offsets})
        urls = {(s, var): DWD_BASE.format(hh=run.hour, var=var)
                + DWD_FILE.format(run=run.to_pydatetime(), step=s, VAR=var.upper())
                for s in steps for var in DWD_VARS}
        # Greitas patikrinimas: ar paskutinis žingsnis jau paskelbtas
        try:
            if requests.head(urls[(steps[-1], DWD_VARS[-1])], timeout=30).status_code != 200:
                print(f"DWD paleidimas {run:%m.%d %H} UTC dar neparuoštas – imu ankstesnį.", file=sys.stderr)
                continue
        except requests.exceptions.RequestException:
            pass
        print(f"DWD ICON-EU paleidimas {run:%Y-%m-%d %H} UTC, failų: {len(urls)}", file=sys.stderr, flush=True)

        idx_cache = {}

        def sample(key):
            arr, la0, dla, lo0, dlo = decode_grib2(_dwd_download(urls[key]))
            if "ij" not in idx_cache:
                lat = np.array([p["lat"] for p in points])
                lon = np.array([p["lon"] for p in points])
                j = np.rint((lat - la0) / dla).astype(int)
                i = np.rint(((lon - lo0) % 360) / abs(dlo)).astype(int)
                if dlo < 0:
                    i = np.rint(((lo0 - lon) % 360) / abs(dlo)).astype(int)
                if (j < 0).any() or (j >= arr.shape[0]).any() or (i < 0).any() or (i >= arr.shape[1]).any():
                    raise RuntimeError("Kai kurie taškai už ICON-EU ribų")
                idx_cache["ij"] = (j, i)
            j, i = idx_cache["ij"]
            return key, arr[j, i]

        try:
            with ThreadPoolExecutor(max_workers=DWD_WORKERS) as ex:
                got = dict(ex.map(sample, list(urls)))
            if WIND_TYPE == "wind":
                by_step = {st: np.hypot(got[(st, "u_10m")], got[(st, "v_10m")]) for st in steps}
            else:
                by_step = {st: got[(st, "vmax_10m")] for st in steps}
        except DwdMissing as ex:
            print(f"! Trūksta failo ({ex}) – imu ankstesnį paleidimą.", file=sys.stderr)
            continue

        rows = {}
        for h, o in zip(hours, offsets):
            loc = h.tz_convert(tz).tz_localize(None)
            rows[loc] = by_step[_dwd_step_for(o)]
        df = pd.DataFrame.from_dict(rows, orient="index", columns=[p["id"] for p in points])
        df.attrs["missing"] = 0
        df.attrs["source"] = f"DWD ICON-EU, paleidimas {run:%m.%d %H} UTC"
        return df
    raise RuntimeError("Nepavyko rasti tinkamo DWD ICON-EU paleidimo")


def demo_data(points, day, forecast_days=3):
    """Bandomieji duomenys: audra slenka iš vakarų į rytus + vėjai pietų Prancūzijoje ir Ispanijoje."""
    idx = pd.date_range(day, periods=24 * forecast_days, freq="h")
    t = np.arange(len(idx))
    rng = np.random.default_rng(1)
    cols = {}
    for p in points:
        lat, lon = p["lat"], p["lon"]
        peak_t = 22 + (lon + 10) * 1.6
        strength = max(0.0, (lat - 48.5) / 8)
        g = 14 * strength * np.exp(-((t - peak_t) ** 2) / (2 * 8 ** 2))
        if 42.5 < lat < 45 and 2.5 < lon < 5.5:                       # mistralis / tramontana
            g = g + 12 * np.exp(-((t - 26) ** 2) / (2 * 7 ** 2))
        if 36.0 < lat < 38.5 and -3.5 < lon < -0.5:                   # levantas Almerijos pusėje
            g = g + 12 * np.exp(-((t - 18) ** 2) / (2 * 6 ** 2)) * (1 - abs(lon + 2) / 1.5)
        base = 7 + 3 * np.sin(t / 7 + lon) + rng.normal(0, 0.8, len(t))
        cols[p["id"]] = pd.Series(np.clip(base + g, 0, None) * 1.05, index=idx)
    return pd.DataFrame(cols)


# =====================================================================
# Skaičiavimai
# =====================================================================
def to_bft(ms):
    """m/s -> Boforto balas (0–12)."""
    arr = np.nan_to_num(np.asarray(ms, dtype=float), nan=0.0)
    return np.searchsorted(BFT_LIMITS, arr, side="right")


def find_intervals(mask: pd.Series, gap_h: int):
    """Grąžina [(pradžia, pabaiga)] iš eilės einančioms valandoms, kur mask=True."""
    times = list(mask.index[mask.values])
    if not times:
        return []
    out = [[times[0], times[0]]]
    for tm in times[1:]:
        if (tm - out[-1][1]) <= pd.Timedelta(hours=gap_h + 1):
            out[-1][1] = tm
        else:
            out.append([tm, tm])
    return [tuple(x) for x in out]


def analyse(gust, points, t_from, t_to):
    """Kiekvienam regionui: laikotarpiai, maks. balas, vietos, taškų maksimumai."""
    sel = (gust.index >= t_from) & (gust.index <= t_to)
    g_win = gust[sel]
    by_region = {rk: [p for p in points if p["region"] == rk] for rk in REGIONS}
    res = {}
    for rk, rpts in by_region.items():
        ids = [p["id"] for p in rpts if p["id"] in g_win.columns]
        place_of = {p["id"]: p["place"] for p in rpts}
        ms = g_win[ids]
        bft = pd.DataFrame(to_bft(ms.values), index=ms.index, columns=ids)
        region_bft = bft.max(axis=1) if ids else pd.Series(dtype=int)

        def exceeds_at(t):
            if t not in gust.index or not ids:
                return False
            return int(to_bft(gust.loc[t, ids].values).max()) >= MIN_BFT

        intervals = []
        for a, b in find_intervals(region_bft >= MIN_BFT, MERGE_GAP_HOURS):
            seg = bft.loc[a:b]
            peak_by_id = seg.max(axis=0)
            hot = peak_by_id[peak_by_id >= MIN_BFT]
            place_info = {}   # vieta -> [maks. balas, pirma valanda, paskutinė valanda]
            for pid, v in hot.items():
                pl = place_of[pid]
                hrs = seg.index[seg[pid].values >= MIN_BFT]
                info = place_info.setdefault(pl, [0, hrs.min(), hrs.max()])
                info[0] = max(info[0], int(v))
                info[1] = min(info[1], hrs.min())
                info[2] = max(info[2], hrs.max())
            places = sorted(((pl, i[0], i[1], i[2]) for pl, i in place_info.items()),
                            key=lambda x: (-x[1], x[2], x[0]))
            intervals.append({
                "start": a, "end": b,
                "bft": int(seg.values.max()),
                "ms": float(ms.loc[a:b].values.max()),
                "places": places,
                "open_start": a <= g_win.index.min() and exceeds_at(a - pd.Timedelta(hours=1)),
                "open_end": b >= g_win.index.max() and exceeds_at(b + pd.Timedelta(hours=1)),
            })
        point_peak = {pid: int(bft[pid].max()) for pid in ids}
        point_ms = {pid: float(ms[pid].max()) for pid in ids}
        res[rk] = {"intervals": intervals,
                   "max_bft": int(region_bft.max()) if len(region_bft) else 0,
                   "point_peak": point_peak, "point_ms": point_ms}
    return res


# =====================================================================
# Tekstas ir HTML
# =====================================================================
def fmt_t(ts):
    return ts.strftime("%m.%d %H:%M")


def fmt_t_short(ts):
    return ts.strftime("%m.%d %H")


def interval_str(iv, lang):
    T = TEXT[lang]
    s = fmt_t(iv["start"]) if iv["start"] == iv["end"] else f"{fmt_t(iv['start'])} – {fmt_t(iv['end'])}"
    extras = ([T["now"]] if iv["open_start"] else []) + ([T["later"]] if iv["open_end"] else [])
    return s + (" (" + ", ".join(extras) + ")" if extras else "")


def strength_str(iv, lang):
    T = TEXT[lang]
    return f"{T['gusts']} {T['up_to']} {iv['bft']} Bft ({iv['ms']:.0f} m/s)"


def span_str(a, b, lang):
    if a == b:
        return f"{a:%m.%d %H}:00"
    if a.date() == b.date():
        return f"{a:%m.%d %H}:00–{b:%H}:00"
    return f"{a:%m.%d %H}:00–{b:%m.%d %H}:00"


DIRECTIONS = {   # 8 krypčių pavadinimai (prieš regiono vardą)
    "lt": ["Rytų", "Šiaurės rytų", "Šiaurės", "Šiaurės vakarų", "Vakarų", "Pietvakarių", "Pietų", "Pietryčių"],
    "en": ["Eastern", "North-eastern", "Northern", "North-western", "Western", "South-western",
           "Southern", "South-eastern"],
}
NO_DIRECTION = {"luxembourg"}          # per mažos šalys – kryptis nerašoma


def region_part(rk, lat, lon, lang="lt"):
    """Pvz. „Pietryčių Ispanija“: kurioje regiono dalyje yra vieta."""
    name = REGIONS[rk][lang]
    if rk in NO_DIRECTION:
        return name
    if rk == "channel":
        east = lon > -0.5
        return (("Rytinis" if east else "Vakarinis") + " Lamanšas") if lang == "lt" else \
               ("Eastern" if east else "Western") + " Channel"
    lat0, lat1, lon0, lon1 = REGION_BBOX[rk]
    k = math.cos(math.radians((lat0 + lat1) / 2))
    u = (lon - (lon0 + lon1) / 2) * k / max((lon1 - lon0) * k / 2, 0.1)
    v = (lat - (lat0 + lat1) / 2) / max((lat1 - lat0) / 2, 0.1)
    if math.hypot(u, v) < 0.35:
        return ("Centrinė " if lang == "lt" else "Central ") + name
    sector = int(((math.degrees(math.atan2(v, u)) + 22.5) % 360) // 45)
    return f"{DIRECTIONS[lang][sector]} {name}"


REGION_BBOX = {}   # užpildoma build_points(): (lat_min, lat_max, lon_min, lon_max)
PLACE_COORDS = {(rk, n): (la, lo) for rk, reg in REGIONS.items() for n, la, lo in reg["points"]}


def place_lines(iv, lang="lt", rk=None):
    """Vietų sąrašas: viena eilutė vienai vietai."""
    shown = iv["places"][:MAX_PLACES_TEXT]
    if rk is None:
        out = [f"{name} – {b} Bft, {span_str(a, e, lang)}" for name, b, a, e in shown]
    else:
        groups = {}   # regiono dalis -> vietos (tvarka pagal stiprumą išlaikoma)
        for name, b, a, e in shown:
            la, lo = PLACE_COORDS[(rk, name)]
            groups.setdefault(region_part(rk, la, lo, lang), []).append((name, b, a, e))
        if len(groups) >= 4 and rk != "channel":   # zona dengia beveik visą šalį
            whole = (f"{REGIONS[rk][lang]} – didžioji dalis" if lang == "lt"
                     else f"Most of {REGIONS[rk][lang]}")
            groups = {whole: list(shown)}
        out = []
        for part, items in groups.items():
            out.append("# " + part)
            out += [f"  {name} – {b} Bft, {span_str(a, e, lang)}" for name, b, a, e in items]
    rest = len(iv["places"]) - MAX_PLACES_TEXT
    if rest > 0:
        out.append(f"+{rest} " + ("kitos vietos" if lang == "lt" else "more places"))
    return out


def build_text(res, lang, t_from, t_to):
    T = TEXT[lang]
    lines = [T["title"].format(bft=MIN_BFT),
             f"{T['period']}: {fmt_t(t_from)} – {fmt_t(t_to)} ({TZ_LABEL[lang]})", ""]
    quiet = []
    order = sorted(REGIONS, key=lambda rk: -res[rk]["max_bft"])
    for rk in order:
        r = res[rk]
        if not r["intervals"]:
            quiet.append(REGIONS[rk][lang])
            continue
        lines.append(f"{REGIONS[rk][lang]}:")
        for iv in r["intervals"]:
            lines.append(f"  • {interval_str(iv, lang)} — {strength_str(iv, lang)}")
            lines += [f"      {pl[2:]}" if pl.startswith("# ") else f"      {pl}"
                      for pl in place_lines(iv, lang, rk)]
    if len(quiet) == len(REGIONS):
        lines.append(T["none_at_all"].format(bft=MIN_BFT))
    elif quiet:
        lines += ["", f"{T['no_warn']}: {', '.join(REGIONS[rk][lang] for rk in REGIONS if REGIONS[rk][lang] in quiet)}"]
    return "\n".join(lines)


def build_email_json(res, lang, t_from, t_to, ts, map_path, today):
    """Microsoft Graph sendMail užklausa: HTML tekstas + žemėlapis tiesiai laiške (inline)."""
    img = ""
    attachments = []
    if map_path and Path(map_path).exists():
        img = ('<p><img src="cid:vejo_zemelapis" width="760" alt="Vėjo žemėlapis" '
               'style="max-width:100%;height:auto;border:1px solid #ddd"></p>')
        attachments.append({
            "@odata.type": "#microsoft.graph.fileAttachment",
            "name": "vejo_zemelapis.png",
            "contentType": "image/png",
            "contentId": "vejo_zemelapis",
            "isInline": True,
            "contentBytes": base64.b64encode(Path(map_path).read_bytes()).decode("ascii"),
        })
    body_html = build_html(res, lang, t_from, t_to, ts, img_html=img)
    msg = {
        "subject": f"{EMAIL_SUBJECT[lang]} {today:%Y-%m-%d}",
        "body": {"contentType": "HTML", "content": body_html},
        "toRecipients": [{"emailAddress": {"address": a}} for a in EMAIL_TO],
        "attachments": attachments,
    }
    if EMAIL_BCC:
        msg["bccRecipients"] = [{"emailAddress": {"address": a}} for a in EMAIL_BCC]
    return {"message": msg, "saveToSentItems": True}


def build_html(res, lang, t_from, t_to, ts, img_html=""):
    T = TEXT[lang]
    e = html.escape
    td = 'style="padding:6px 10px;border:1px solid #ddd;vertical-align:top"'
    rows, quiet = [], []
    order = sorted(REGIONS, key=lambda rk: -res[rk]["max_bft"])
    for rk in order:
        ivs = res[rk]["intervals"]
        if not ivs:
            quiet.append(REGIONS[rk][lang])
            continue
        for i, iv in enumerate(ivs):
            col = bft_color(iv["bft"])
            fg = "#3d2c00" if iv["bft"] <= 8 else "#fff"
            name_cell = (f'<td rowspan="{len(ivs)}" style="padding:6px 10px;border:1px solid #ddd;'
                         f'font-weight:bold;vertical-align:top">{e(REGIONS[rk][lang])}</td>') if i == 0 else ""
            rows.append(
                "<tr>" + name_cell +
                f'<td style="padding:6px 10px;border:1px solid #ddd;background:{col};color:{fg};'
                f'font-weight:bold;text-align:center;white-space:nowrap">{iv["bft"]} Bft<br>'
                f'<span style="font-weight:normal;font-size:11px">{iv["ms"]:.0f} m/s</span></td>'
                f'<td {td}>{e(interval_str(iv, lang))}</td>'
                f'<td {td}>{"<br>".join(("<b>" + e(x[2:]) + "</b>") if x.startswith("# ") else ("&nbsp;&nbsp;" + e(x.strip())) for x in place_lines(iv, lang, rk))}</td></tr>')
    head = (f'<p style="font-family:Arial,sans-serif;font-size:14px"><b>'
            f'{e(T["title"].format(bft=MIN_BFT))}</b><br>'
            f'{e(T["period"])}: {e(fmt_t(t_from))} – {e(fmt_t(t_to))} ({e(TZ_LABEL[lang])})</p>')
    if rows:
        th = 'style="padding:6px 10px;border:1px solid #ddd;text-align:left"'
        table = ('<table style="border-collapse:collapse;font-family:Arial,sans-serif;font-size:13px">'
                 f'<tr style="background:#f3f3f3"><th {th}>{e(T["region"])}</th><th {th}>{e(T["max"])}</th>'
                 f'<th {th}>{e(T["when"])}</th><th {th}>{e(T["places"])}</th></tr>'
                 + "".join(rows) + "</table>")
    else:
        table = f'<p style="font-family:Arial,sans-serif">{e(T["none_at_all"].format(bft=MIN_BFT))}</p>'
    q = (f'<p style="font-family:Arial,sans-serif;font-size:13px;color:#555">'
         f'{e(T["no_warn"])}: {e(", ".join(quiet))}</p>') if quiet and rows else ""
    src = (f'<p style="font-family:Arial,sans-serif;font-size:11px;color:#888">'
           f'{e(T["source"].format(model=SOURCE_DESC, ts=ts))}</p>')
    return head + img_html + table + q + src


# =====================================================================
# Žemėlapis
# =====================================================================
def bft_color(b):
    return LEVEL_COLORS["danger"] if b >= DANGER_BFT else LEVEL_COLORS["attention"]


def _bft_color_old(b):
    return BFT_COLORS.get(min(b, 11), BFT_COLORS[8])


def _fill_nan_outward(Z, steps=2):
    """Užpildo NaN langelius prie sienos kaimynų maksimumu, kad zonos siektų pakrantę."""
    Z = Z.copy()
    for _ in range(steps):
        P = np.pad(Z, 1, constant_values=np.nan)
        neigh = np.stack([P[1 + dy:P.shape[0] - 1 + dy, 1 + dx:P.shape[1] - 1 + dx]
                          for dy in (-1, 0, 1) for dx in (-1, 0, 1) if dy or dx])
        with np.errstate(all="ignore"):
            nb = np.nanmax(np.where(np.isnan(neigh), -np.inf, neigh), axis=0)
        nb[np.isinf(nb)] = np.nan
        mask = np.isnan(Z) & ~np.isnan(nb)
        Z[mask] = nb[mask]
    return Z


def _land_clip_patch(ax, rings):
    """Visų stebimų šalių ribos kaip vienas kirpimo kontūras."""
    from matplotlib.patches import PathPatch
    paths = [MplPath(np.array(r)) for rr in rings.values() for r in rr]
    if not paths:
        return None
    compound = MplPath.make_compound_path(*paths)
    patch = PathPatch(compound, transform=ax.transData, facecolor="none", edgecolor="none")
    ax.add_patch(patch)
    return patch


def make_map(res, points, geo, lang, t_from, t_to, path, ts):
    T = TEXT[lang]
    x0, x1, y0, y1 = MAP_EXTENT
    fig = plt.figure(figsize=(16.5, 10.5), dpi=130)
    ax = fig.add_axes([0.01, 0.04, 0.70, 0.86])
    side = fig.add_axes([0.725, 0.04, 0.27, 0.86])
    side.axis("off")
    ax.set_facecolor(SEA)
    ax.set_xlim(x0, x1)
    ax.set_ylim(y0, y1)
    ax.set_aspect(1 / math.cos(math.radians(48)))
    ax.set_xticks([])
    ax.set_yticks([])
    for s in ax.spines.values():
        s.set_color("#c8c8c8")
    halo = [pe.withStroke(linewidth=3.2, foreground="white")]

    # 1. Šalys: stebimos – šviesios, kitos – pilkos
    rings = region_rings(geo)
    if geo:
        for f in geo["features"]:
            rk = feature_region(f.get("properties", {}))
            for ring in exterior_rings(f.get("geometry")):
                xs = [c[0] for c in ring]
                ys = [c[1] for c in ring]
                if max(xs) < x0 - 5 or min(xs) > x1 + 5 or max(ys) < y0 - 5 or min(ys) > y1 + 5:
                    continue
                ax.add_patch(Polygon(list(zip(xs, ys)), closed=True,
                                     facecolor=REGION_FILL if rk else OTHER_LAND,
                                     edgecolor="none", zorder=1))

    # 2. Pavojingos zonos – glotnios spalvotos zonos (ne langeliai)
    pmap = {p["id"]: p for p in points}
    grid = [(p["lon"], p["lat"], res[p["region"]]["point_ms"].get(p["id"], np.nan))
            for p in points if p["name"] is None]
    if grid:
        lons = np.unique(np.round([g[0] for g in grid], 3))
        lats = np.unique(np.round([g[1] for g in grid], 3))
        lon_full = np.arange(lons.min() - GRID_STEP, lons.max() + 2 * GRID_STEP, GRID_STEP)
        lat_full = np.arange(lats.min() - GRID_STEP, lats.max() + 2 * GRID_STEP, GRID_STEP)
        Z = np.full((len(lat_full), len(lon_full)), np.nan)
        for lo, la, v in grid:
            i = int(round((la - lat_full[0]) / GRID_STEP))
            j = int(round((lo - lon_full[0]) / GRID_STEP))
            if not np.isnan(v):
                Z[i, j] = v if np.isnan(Z[i, j]) else max(Z[i, j], v)
        Z = _fill_nan_outward(Z, steps=2)
        Zf = np.nan_to_num(Z, nan=0.0)
        try:   # glotninimas – 4 kartus tankesnis tinklelis
            from scipy.ndimage import zoom
            Zf = zoom(Zf, 4, order=1)
            lon_f = np.linspace(lon_full[0], lon_full[-1], Zf.shape[1])
            lat_f = np.linspace(lat_full[0], lat_full[-1], Zf.shape[0])
        except ImportError:
            lon_f, lat_f = lon_full, lat_full
        levels = [BFT_LIMITS[MIN_BFT - 1], BFT_LIMITS[DANGER_BFT - 1], 99]
        colors = [LEVEL_COLORS["attention"], LEVEL_COLORS["danger"]]
        cs = ax.contourf(lon_f, lat_f, Zf, levels=levels, colors=colors, alpha=0.85, zorder=2)
        clip = _land_clip_patch(ax, rings)
        if clip is not None:
            for coll in getattr(cs, "collections", [cs]):
                coll.set_clip_path(clip)
    else:   # be sienų failo – tik miestų taškai
        for rk in REGIONS:
            for pid, b in res[rk]["point_peak"].items():
                if b >= MIN_BFT:
                    p = pmap[pid]
                    ax.scatter(p["lon"], p["lat"], s=160, color=bft_color(b), alpha=0.85,
                               edgecolor="none", zorder=2)

    # Jūros zonų (Lamanšo) kontūras punktyru
    for rk, reg in REGIONS.items():
        if reg.get("polygon"):
            xs, ys = zip(*reg["polygon"])
            ax.plot(xs, ys, color="#4a7fb0", linewidth=0.9, linestyle=(0, (4, 3)), zorder=3)
            ax.text(-5.6, 48.15, reg[lang], fontsize=8.5, color="#2f5f8a", style="italic",
                    zorder=6, path_effects=halo)

    # 3. Sienos virš zonų
    if geo:
        for f in geo["features"]:
            rk = feature_region(f.get("properties", {}))
            for ring in exterior_rings(f.get("geometry")):
                xs = [c[0] for c in ring]
                ys = [c[1] for c in ring]
                if max(xs) < x0 - 5 or min(xs) > x1 + 5 or max(ys) < y0 - 5 or min(ys) > y1 + 5:
                    continue
                ax.plot(xs, ys, color="#6f6f6f" if rk else "#b0b0b0",
                        linewidth=0.7 if rk else 0.4, zorder=3)

    # 4. Tik svarbiausi miestai: po MAX_LABELS_MAP stipriausius kiekvienoje šalyje
    placed = []

    def free(bx0, by0, bx1, by1):
        return all(bx1 < a0 or bx0 > a1 or by1 < b0 or by0 > b1 for a0, b0, a1, b1 in placed)

    candidates = []
    for rk, reg in REGIONS.items():
        place_peak = {}
        for iv in res[rk]["intervals"]:
            for name, b, *_ in iv["places"]:
                place_peak[name] = max(place_peak.get(name, 0), b)
        top = sorted(place_peak.items(), key=lambda kv: (-kv[1], kv[0]))[:MAX_LABELS_MAP]
        coords = {n: (lat, lon) for n, lat, lon in reg["points"]}
        candidates += [(b, n, *coords[n]) for n, b in top]
    for b, name, lat, lon in sorted(candidates, key=lambda c: -c[0]):
        label = name.split(" (")[0]
        w, h = len(label) * 0.19, 0.5
        for tx, ty, ha in [(lon + 0.2, lat + 0.05, "left"), (lon - 0.2, lat + 0.05, "right"),
                           (lon + 0.2, lat - 0.5, "left"), (lon - 0.2, lat - 0.5, "right")]:
            bx0, bx1 = (tx, tx + w) if ha == "left" else (tx - w, tx)
            if free(bx0, ty, bx1, ty + h):
                placed.append((bx0, ty, bx1, ty + h))
                ax.scatter(lon, lat, s=20, color="#1f1f1f", edgecolor="white", linewidth=0.8, zorder=5)
                ax.text(tx, ty, label, fontsize=9, ha=ha, va="bottom", color="#1f1f1f",
                        zorder=6, path_effects=halo)
                break

    # 5. Šoninė santrauka: šalys pagal stiprumą
    ax.set_title(T["title"].format(bft=MIN_BFT), fontsize=16, fontweight="bold", loc="left", pad=24)
    ax.text(0, 1.012, f"{fmt_t(t_from)} – {fmt_t(t_to)} ({TZ_LABEL[lang]})", transform=ax.transAxes,
            fontsize=12, color="#444444", va="bottom")
    order = sorted(REGIONS, key=lambda rk: (-res[rk]["max_bft"], REGIONS[rk][lang]))
    warned = [rk for rk in order if res[rk]["intervals"]]
    quiet = [REGIONS[rk][lang] for rk in order if not res[rk]["intervals"]]
    MAX_IV = 2   # kiek laikotarpių rodyti vienai šaliai (likę – „+N“)

    def iv_lines(rk):
        n = len(res[rk]["intervals"])
        return min(n, MAX_IV) + (1 if n > MAX_IV else 0)

    # Kiek vietos reikia; jei netelpa – viskas proporcingai sumažinama
    need = 0.05 + sum(0.034 + 0.026 * iv_lines(rk) + 0.012 for rk in warned)
    if quiet:
        need += 0.04 + 0.028 * len(_wrap(", ".join(quiet), 42))
    k = min(1.0, 0.97 / need)
    fk = max(0.72, k)        # šriftų mažinimas (ne mažiau kaip 72 %)

    y = 0.985
    side.text(0, y, T["region"] if lang == "en" else "Regionai", fontsize=12 * fk, fontweight="bold",
              va="top", transform=side.transAxes)
    y -= 0.05 * k
    for rk in warned:
        r = res[rk]
        b = r["max_bft"]
        bh = 0.03 * k
        side.add_patch(Rectangle((0, y - bh * 0.8), 0.085, bh, transform=side.transAxes,
                                 facecolor=bft_color(b), edgecolor="none"))
        side.text(0.0425, y - bh * 0.3, str(b), transform=side.transAxes, ha="center", va="center",
                  fontsize=10.5 * fk, fontweight="bold", color="white" if b >= 9 else "#3d2c00")
        side.text(0.11, y - bh * 0.3, REGIONS[rk][lang], transform=side.transAxes, va="center",
                  fontsize=11 * fk, fontweight="bold")
        y -= 0.034 * k
        for iv in r["intervals"][:MAX_IV]:
            if iv["start"] == iv["end"]:
                txt = fmt_t(iv["start"])
            elif iv["start"].date() == iv["end"].date():
                txt = f"{fmt_t(iv['start'])}–{iv['end']:%H:%M}"
            else:
                txt = f"{fmt_t(iv['start'])} – {fmt_t(iv['end'])}"
            side.text(0.11, y, txt, transform=side.transAxes, va="center", fontsize=9.5 * fk,
                      color="#444444")
            y -= 0.026 * k
        if len(r["intervals"]) > MAX_IV:
            side.text(0.11, y, ("dar " if lang == "lt" else "+") + f"{len(r['intervals']) - MAX_IV}" + (" laikotarp." if lang == "lt" else " more"),
                      transform=side.transAxes, va="center", fontsize=9 * fk, color="#777777")
            y -= 0.026 * k
        y -= 0.012 * k
    if quiet:
        y -= 0.01 * k
        side.text(0, y, f"{T['no_warn']}:", transform=side.transAxes, va="top", fontsize=10 * fk,
                  fontweight="bold", color="#555555")
        side.text(0, y - 0.03 * k, "\n".join(_wrap(", ".join(quiet), 42)), transform=side.transAxes,
                  va="top", fontsize=10 * fk, color="#555555", linespacing=1.4)

    # 6. Legenda
    lo, mid = BFT_LIMITS[MIN_BFT - 1], BFT_LIMITS[DANGER_BFT - 1]
    if lang == "lt":
        labs = (f"Dėmesio: {MIN_BFT} Bft ({lo:.1f}–{mid - 0.1:.1f} m/s)",
                f"Pavojinga: ≥{DANGER_BFT} Bft (≥{mid:.1f} m/s)")
    else:
        labs = (f"Caution: {MIN_BFT} Bft ({lo:.1f}–{mid - 0.1:.1f} m/s)",
                f"Danger: ≥{DANGER_BFT} Bft (≥{mid:.1f} m/s)")
    handles = [Patch(facecolor=LEVEL_COLORS["attention"], alpha=0.85, label=labs[0]),
               Patch(facecolor=LEVEL_COLORS["danger"], alpha=0.85, label=labs[1])]
    ax.legend(handles=handles, loc="lower right", fontsize=9, framealpha=0.95,
              title=T["gusts"].capitalize(), title_fontsize=9)
    fig.text(0.01, 0.012, T["source"].format(model=SOURCE_DESC, ts=ts), fontsize=7.5, color="#888888")
    fig.savefig(path, facecolor="white")
    plt.close(fig)


def _wrap(text, width):
    words, lines, cur = text.split(", "), [], ""
    for w in words:
        add = (", " if cur else "") + w
        if len(cur) + len(add) > width and cur:
            lines.append(cur + ",")
            cur = w
        else:
            cur += add
    if cur:
        lines.append(cur)
    return lines


# =====================================================================
# Pagrindinė dalis
# =====================================================================
DAY_START, DAY_END = 7, 14   # dienos žemėlapis 07–14, nakties – 14–07


def report_windows(today, slot):
    """
    Grąžina žemėlapių laikotarpius [(nuo, iki), ...]:
      rytinė:                šiandien 07–14,  šiandien 14 – rytoj 07
      popietinė:             šiandien 14 – rytoj 07,  rytoj 07–14
      penktadienio popietė:  Pn 14 – Š 07,  Š 07–14,  Š 14 – Pr 07 (savaitgalis)
    """
    d = pd.Timedelta(days=1)
    h = lambda x: pd.Timedelta(hours=x)  # noqa: E731
    if slot == "am":
        return [(today + h(DAY_START), today + h(DAY_END)),
                (today + h(DAY_END), today + d + h(DAY_START))]
    w = [(today + h(DAY_END), today + d + h(DAY_START)),
         (today + d + h(DAY_START), today + d + h(DAY_END))]
    if FRIDAY_UNTIL_MONDAY and today.weekday() == 4:
        w.append((today + d + h(DAY_END), today + 3 * d + h(DAY_START)))
    return w


def combine_images(paths, out):
    """Sujungia kelis žemėlapius į vieną PNG (vienas po kitu) – laiške vienas priedas."""
    from PIL import Image
    ims = [Image.open(p).convert("RGB") for p in paths]
    w = max(i.width for i in ims)
    canvas = Image.new("RGB", (w, sum(i.height for i in ims) + 20 * (len(ims) - 1)), "white")
    y = 0
    for i in ims:
        canvas.paste(i, (0, y))
        y += i.height + 20
    canvas.save(out, optimize=True)


def main():
    ap = argparse.ArgumentParser(description="Vėjo gūsių (Boforto) įspėjimai")
    ap.add_argument("--lang", choices=["lt", "en"], default="lt")
    ap.add_argument("--date", help="ataskaitos data YYYY-MM-DD (numatyta: šiandien)")
    ap.add_argument("--slot", choices=["am", "pm"],
                    help="am = nuo 08:00, pm = nuo 14:00 (numatyta: pagal paleidimo laiką)")
    ap.add_argument("--demo", action="store_true", help="bandomieji duomenys be orų API")
    ap.add_argument("--geojson", help="vietinis sienų GeoJSON failas (nebūtina)")
    ap.add_argument("--no-map", action="store_true")
    args = ap.parse_args()

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    t_start = time.time()

    today = pd.Timestamp(args.date) if args.date else \
        pd.Timestamp(dt.datetime.now(ZoneInfo(TIMEZONE)).date())
    slot = args.slot or ("pm" if dt.datetime.now(ZoneInfo(TIMEZONE)).hour >= PM_FROM_HOUR else "am")
    windows = report_windows(today, slot)
    t_from, t_to = windows[0][0], windows[-1][1]
    print(f"Ataskaita: {'popietinė' if slot == 'pm' else 'rytinė'}; žemėlapiai: "
          + "; ".join(f"{a:%m.%d %H}–{b:%m.%d %H}" for a, b in windows), file=sys.stderr)
    days_ahead = int((t_to.normalize() - today) / pd.Timedelta(days=1))
    ts = dt.datetime.now(ZoneInfo(TIMEZONE)).strftime("%Y-%m-%d %H:%M")

    geo = load_geojson(args.geojson)
    points = build_points(region_rings(geo))
    n_grid = sum(p["name"] is None for p in points)
    print(f"Taškų: {len(points)} (tinklelio {n_grid}, miestų {len(points) - n_grid})", file=sys.stderr)

    # Tik tiek dienų, kiek reikia (+1 diena patikrinti, ar vėjas tęsiasi po pabaigos)
    forecast_days = days_ahead + 2
    global SOURCE_DESC
    if args.demo:
        gust = demo_data(points, today, forecast_days)
        SOURCE_DESC = "bandomieji duomenys"
    elif DATA_SOURCE == "dwd":
        gust = fetch_dwd(points, t_from - pd.Timedelta(hours=1), t_to + pd.Timedelta(hours=1))
        SOURCE_DESC = gust.attrs["source"] + " (Deutscher Wetterdienst, CC BY 4.0)"
    else:
        gust = fetch_open_meteo(points, forecast_days)
        SOURCE_DESC = f"Open-Meteo.com (CC BY 4.0), modelis {MODEL}"

    res = analyse(gust, points, t_from, t_to)
    text = build_text(res, args.lang, t_from, t_to)
    n_missing = gust.attrs.get("missing", 0)
    if n_missing:
        note = (f"Pastaba: negauta duomenų {n_missing} iš {len(points)} taškų (Open-Meteo neatsakė)."
                if args.lang == "lt" else
                f"Note: no data for {n_missing} of {len(points)} points (Open-Meteo did not respond).")
        text += "\n\n" + note
    (OUTPUT_DIR / "vejo_ispejimai.txt").write_text(text, encoding="utf-8")
    html_out = build_html(res, args.lang, t_from, t_to, ts)
    if n_missing:
        html_out += (f'<p style="font-family:Arial,sans-serif;font-size:12px;color:#b00">'
                     f'{html.escape(note)}</p>')
    (OUTPUT_DIR / "vejo_ispejimai.html").write_text(html_out, encoding="utf-8")
    print(text)

    if not args.no_map:
        for old in OUTPUT_DIR.glob("vejo_zemelapis_*.png"):
            old.unlink()
        parts = []
        for n, (a, b) in enumerate(windows, 1):
            # Žemėlapio laikotarpis: [a, b) – paskutinė valanda b-1, kad 14:00 nepatektų į abu
            r = analyse(gust, points, a, b - pd.Timedelta(hours=1))
            weekend = n == 3
            fp = OUTPUT_DIR / ("vejo_zemelapis_savaitgalis.png" if weekend else f"vejo_zemelapis_{n}.png")
            make_map(r, points, geo, args.lang, a, b, fp, ts)
            if not weekend:          # savaitgalio žemėlapis siunčiamas atskiru laišku
                parts.append(fp)
        combine_images(parts, OUTPUT_DIR / "vejo_zemelapis.png")
    if EMAIL_TO or EMAIL_BCC:
        mail = build_email_json(res, args.lang, t_from, t_to, ts,
                                None if args.no_map else OUTPUT_DIR / "vejo_zemelapis.png", today)
        (OUTPUT_DIR / "vejo_laiskas.json").write_text(
            json.dumps(mail, ensure_ascii=False), encoding="utf-8")
    else:
        print("! EMAIL_TO tuščias – vejo_laiskas.json nesukurtas.", file=sys.stderr)
    print(f"\nFailai išsaugoti: {OUTPUT_DIR}", file=sys.stderr)
    print(f"Trukmė: {time.time() - t_start:.0f} s", file=sys.stderr)


if __name__ == "__main__":
    main()
