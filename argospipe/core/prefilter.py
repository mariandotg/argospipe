import re
from datetime import date

from argospipe.config import Preferences
from argospipe.core.extract import generic_technologies
from argospipe.core.models import Discard, JobRecord
from argospipe.core.normalize import normalize_company, normalize_location, normalize_stack

SENIORITY_ORDER = ("intern", "junior", "semi-senior", "senior", "lead", "principal")
# Words that can go with "remote" in a location without naming a place.
REMOTE_FILLER = frozenset({"fully", "100", "job", "worldwide", "anywhere", "global"})
# English names by ISO 3166-1 alpha-2 code; "|" separates alternatives.
COUNTRY_NAMES: dict[str, str] = dict(
    entry.split(" ", 1)
    for entry in """
AD Andorra
AE United Arab Emirates
AF Afghanistan
AG Antigua and Barbuda
AI Anguilla
AL Albania
AM Armenia
AO Angola
AQ Antarctica
AR Argentina
AS American Samoa
AT Austria
AU Australia
AW Aruba
AX Aland Islands
AZ Azerbaijan
BA Bosnia and Herzegovina|Bosnia
BB Barbados
BD Bangladesh
BE Belgium
BF Burkina Faso
BG Bulgaria
BH Bahrain
BI Burundi
BJ Benin
BL Saint Barthelemy
BM Bermuda
BN Brunei
BO Bolivia
BQ Caribbean Netherlands
BR Brazil|Brasil
BS Bahamas
BT Bhutan
BV Bouvet Island
BW Botswana
BY Belarus
BZ Belize
CA Canada
CC Cocos Islands
CD Democratic Republic of the Congo
CF Central African Republic
CG Republic of the Congo
CH Switzerland
CI Ivory Coast|Cote d'Ivoire
CK Cook Islands
CL Chile
CM Cameroon
CN China
CO Colombia
CR Costa Rica
CU Cuba
CV Cape Verde|Cabo Verde
CW Curacao
CX Christmas Island
CY Cyprus
CZ Czechia|Czech Republic
DE Germany
DJ Djibouti
DK Denmark
DM Dominica
DO Dominican Republic
DZ Algeria
EC Ecuador
EE Estonia
EG Egypt
EH Western Sahara
ER Eritrea
ES Spain
ET Ethiopia
FI Finland
FJ Fiji
FK Falkland Islands
FM Micronesia
FO Faroe Islands
FR France
GA Gabon
GB United Kingdom
GD Grenada
GE Georgia
GF French Guiana
GG Guernsey
GH Ghana
GI Gibraltar
GL Greenland
GM Gambia
GN Guinea
GP Guadeloupe
GQ Equatorial Guinea
GR Greece
GS South Georgia
GT Guatemala
GU Guam
GW Guinea-Bissau
GY Guyana
HK Hong Kong
HM Heard Island
HN Honduras
HR Croatia
HT Haiti
HU Hungary
ID Indonesia
IE Ireland
IL Israel
IM Isle of Man
IN India
IO British Indian Ocean Territory
IQ Iraq
IR Iran
IS Iceland
IT Italy
JE Jersey
JM Jamaica
JO Jordan
JP Japan
KE Kenya
KG Kyrgyzstan
KH Cambodia
KI Kiribati
KM Comoros
KN Saint Kitts and Nevis
KP North Korea
KR South Korea
KW Kuwait
KY Cayman Islands
KZ Kazakhstan
LA Laos
LB Lebanon
LC Saint Lucia
LI Liechtenstein
LK Sri Lanka
LR Liberia
LS Lesotho
LT Lithuania
LU Luxembourg
LV Latvia
LY Libya
MA Morocco
MC Monaco
MD Moldova
ME Montenegro
MF Saint Martin
MG Madagascar
MH Marshall Islands
MK North Macedonia
ML Mali
MM Myanmar
MN Mongolia
MO Macao|Macau
MP Northern Mariana Islands
MQ Martinique
MR Mauritania
MS Montserrat
MT Malta
MU Mauritius
MV Maldives
MW Malawi
MX Mexico
MY Malaysia
MZ Mozambique
NA Namibia
NC New Caledonia
NE Niger
NF Norfolk Island
NG Nigeria
NI Nicaragua
NL Netherlands
NO Norway
NP Nepal
NR Nauru
NU Niue
NZ New Zealand
OM Oman
PA Panama
PE Peru
PF French Polynesia
PG Papua New Guinea
PH Philippines
PK Pakistan
PL Poland
PM Saint Pierre and Miquelon
PN Pitcairn
PR Puerto Rico
PS Palestine
PT Portugal
PW Palau
PY Paraguay
QA Qatar
RE Reunion
RO Romania
RS Serbia
RU Russia
RW Rwanda
SA Saudi Arabia
SB Solomon Islands
SC Seychelles
SD Sudan
SE Sweden
SG Singapore
SH Saint Helena
SI Slovenia
SJ Svalbard and Jan Mayen
SK Slovakia
SL Sierra Leone
SM San Marino
SN Senegal
SO Somalia
SR Suriname
SS South Sudan
ST Sao Tome and Principe
SV El Salvador
SX Sint Maarten
SY Syria
SZ Eswatini
TC Turks and Caicos Islands
TD Chad
TF French Southern Territories
TG Togo
TH Thailand
TJ Tajikistan
TK Tokelau
TL Timor-Leste
TM Turkmenistan
TN Tunisia
TO Tonga
TR Turkey|Turkiye
TT Trinidad and Tobago
TV Tuvalu
TW Taiwan
TZ Tanzania
UA Ukraine
UG Uganda
UM US Minor Outlying Islands
US United States
UY Uruguay
UZ Uzbekistan
VA Vatican City
VC Saint Vincent and the Grenadines
VE Venezuela
VG British Virgin Islands
VI US Virgin Islands
VN Vietnam|Viet Nam
VU Vanuatu
WF Wallis and Futuna
WS Samoa
YE Yemen
YT Mayotte
ZA South Africa
ZM Zambia
ZW Zimbabwe
""".strip().splitlines()
)


def age_days(posted_at: str | None, today: date) -> int | None:
    if not posted_at:
        return None
    try:
        return (today - date.fromisoformat(posted_at[:10])).days
    except ValueError:
        return None


def prefilter(
    jobs: list[JobRecord],
    preferences: Preferences,
    *,
    profile_stack: list[str] | None = None,
    today: date | None = None,
) -> tuple[list[JobRecord], list[Discard]]:
    today = today or date.today()
    generic = generic_technologies()
    known_stack = normalize_stack(profile_stack or []) - generic
    kept: list[JobRecord] = []
    discards: list[Discard] = []
    countries: set[str] = set()
    codes: set[str] = set()
    for country in preferences.countries:
        code = country.strip().upper()
        names = [country]
        if code in COUNTRY_NAMES:
            codes.add(code)
            names = COUNTRY_NAMES[code].split("|")
        countries.update(filter(None, map(normalize_location, names)))
    excluded_companies = {
        normalized
        for company in preferences.excluded_companies
        if (normalized := normalize_company(company))
    }

    for job in jobs:
        reasons: list[str] = []
        if (
            job.seniority is not None
            and preferences.min_seniority is not None
            and SENIORITY_ORDER.index(job.seniority)
            < SENIORITY_ORDER.index(preferences.min_seniority)
        ):
            reasons.append(
                f"Seniority {job.seniority} is below minimum {preferences.min_seniority}"
            )

        if (
            job.modality is not None
            and preferences.modalities
            and job.modality not in preferences.modalities
        ):
            reasons.append(f"Modality {job.modality} is not in preferred modalities")

        location = normalize_location(job.location)
        words = set((location or "").split())
        remote_anywhere = "remote" in words and words <= REMOTE_FILLER | {"remote"}
        if (
            countries
            and location
            and not remote_anywhere
            and not any(f" {country} " in f" {location} " for country in countries)
            # Uppercase only: "de" in "Rio de Janeiro" is not Germany.
            and not any(re.search(rf"\b{code}\b", job.location or "") for code in codes)
        ):
            reasons.append(f"Location {job.location} is outside preferred countries")

        age = age_days(job.posted_at, today)
        label = "Posted"
        if age is None:
            age = age_days(job.first_seen, today)
            label = "First seen"
        max_age = preferences.max_age_days
        if max_age is not None and age is not None and age > max_age:
            reasons.append(f"{label} {age} days ago, older than {max_age}")

        company = normalize_company(job.company)
        if company and company in excluded_companies:
            reasons.append(f"Company {job.company} is excluded")

        specific = {
            name: tech
            for tech in job.stack
            for name in normalize_stack([tech])
            if name not in generic
        }
        if known_stack and len(specific) >= 2 and not specific.keys() & known_stack:
            reasons.append(f"Stack {', '.join(specific.values())} shares nothing with the profile")

        if reasons:
            discards.append(
                Discard(fingerprint=job.fingerprint, stage="prefiltered_out", reasons=reasons)
            )
        else:
            kept.append(job)

    return kept, discards
