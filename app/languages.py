"""Languages of audio and subtitle streams, whatever code a file carries: ger, deu and de-CH are all German."""
from __future__ import annotations

import re

# Code, other codes for it, English name: ISO 639 as in Unicode CLDR, where the names in the browser come from too.
_TABLE = """
ab abk Abkhazian; aa aar Afar; af afr Afrikaans; ak aka fat twi tw Akan; sq alb als sqi Albanian; am amh Amharic;
ar ara arb Arabic; an arg Aragonese; hy arm hye Armenian; as asm Assamese; av ava Avaric; ae ave Avestan;
ay aym ayr Aymara; az aze azj Azerbaijani; bm bam Bambara; bn ben Bangla; ba bak Bashkir; eu baq eus Basque;
be bel Belarusian; bi bis Bislama; bs bos Bosnian; br bre Breton; bg bul Bulgarian; my bur mya Burmese;
yue Cantonese; ca cat Catalan; ch cha Chamorro; ce che Chechen; zh chi cmn zho Chinese; cu chu Church Slavic;
cv chv Chuvash; kw cor Cornish; co cos Corsican; cr cre cwd Cree; hr hrv scr Croatian; cs ces cze Czech;
da dan Danish; dv div Divehi; nl dut nld Dutch; dz adp dzo Dzongkha; en eng English; eo epo Esperanto;
et ekk est Estonian; ee ewe Ewe; fo fao Faroese; fj fij Fijian; tl tgl fil Filipino; fi fin Finnish;
fr fra fre French; ff fuc ful Fula; gl glg Galician; lg lug Ganda; ka geo kat Georgian; de deu ger German;
el ell gre Greek; gn grn gug Guarani; gu guj prp Gujarati; ht hat Haitian Creole; ha hau Hausa; he heb iw Hebrew;
hz her Herero; hi hin Hindi; ho hmo Hiri Motu; hu hun Hungarian; is ice isl Icelandic; io ido Ido; ig ibo Igbo;
id in ind Indonesian; ia ina Interlingua; ie ile Interlingue; iu ike iku Inuktitut; ik esk ipk Inupiaq;
ga gle Irish; it ita Italian; ja jpn Japanese; jv jav jaw jw Javanese; kl kal Kalaallisut; kn kan Kannada;
kr kau knc Kanuri; ks kas Kashmiri; kk kaz Kazakh; km khm Khmer; ki kik Kikuyu; rw kin Kinyarwanda;
kv kom kpv Komi; kg kng kon Kongo; ko kor Korean; kj kua Kuanyama; ku kmr kur Kurdish; ky kir Kyrgyz; lo lao Lao;
la lat Latin; lv lav lvs Latvian; li lim Limburgish; ln lin Lingala; lt lit Lithuanian; lu lub Luba-Katanga;
lb ltz Luxembourgish; mk mac mkd Macedonian; mg mlg plt Malagasy; ms may msa zsm Malay; ml mal Malayalam;
mt mlt Maltese; gv glv Manx; mi mao mri Māori; mr mar Marathi; mh mah Marshallese; mn drh khk mon Mongolian;
na nau Nauru; nv nav Navajo; ng ndo Ndonga; ne nep npi Nepali; nd nde North Ndebele; se sme Northern Sami;
no nor nb nob nn nno Norwegian; ny nya Nyanja; oc oci Occitan; or ori ory Odia; oj ojg oji Ojibwa;
om gaz orm Oromo; os oss Ossetic; pi pli Pali; ps pbu pus Pashto; fa fas per pes Persian; pl pol Polish;
pt por Portuguese; pa pan Punjabi; qu que quz Quechua; ro mo mol ron rum Romanian; rm roh Romansh; rn run Rundi;
ru rus Russian; sm smo Samoan; sg sag Sango; sa cls san Sanskrit; sc src srd Sardinian; gd gla Scottish Gaelic;
sr scc srp Serbian; sn sna Shona; ii iii Sichuan Yi; sd snd Sindhi; si sin Sinhala; sk slk slo Slovak;
sl slv Slovenian; so som Somali; nr nbl South Ndebele; st sot Southern Sotho; es spa Spanish; su sun Sundanese;
sw swa swh Swahili; ss ssw Swati; sv swe Swedish; gsw Swiss German; ty tah Tahitian; tg tgk Tajik; ta tam Tamil;
tt tat Tatar; te tel Telugu; th tha Thai; bo bod tib Tibetan; ti tir Tigrinya; to ton Tongan; ts tso Tsonga;
tn tsn Tswana; tr tur Turkish; tk tuk Turkmen; uk ukr Ukrainian; ur urd Urdu; ug uig Uyghur; uz uzb uzn Uzbek;
ve ven Venda; vi vie Vietnamese; vo vol Volapük; wa wln Walloon; cy cym wel Welsh; fy fry Western Frisian;
wo wol Wolof; xh xho Xhosa; yi ji ydd yid Yiddish; yo yor Yoruba; za zha zyb Zhuang; zu zul Zulu;
"""

NAMES: dict[str, str] = {}  # by code, sorted by name
_CODES: dict[str, str] = {}  # every other way to write one -> code
for _entry in _TABLE.replace("\n", " ").split(";"):
    if _found := re.fullmatch(r"([a-z ]+) ([A-Z].+)", _entry.strip()):
        _code, *_others = _found[1].split()
        NAMES[_code] = _found[2]
        _CODES.update(dict.fromkeys([_code, *_others, _found[2].casefold()], _code))

# Set when nobody knows the language, when there is none, or several at once
_UNDEFINED = {"und", "unk", "mis", "mul", "zxx"}


def code_of(value: object) -> str | None:
    """The code for a code, a tag such as pt-BR or an English name: two letters if the language has some, else
    three, also for the rare ones without an entry above. None when it says no language."""
    text = str(value or "").strip().casefold()
    base = re.split(r"[-_]", text)[0]
    if text in _CODES or base in _CODES:
        return _CODES.get(text) or _CODES[base]
    known = re.fullmatch(r"[a-z]{3}", base) and base not in _UNDEFINED and not "qaa" <= base <= "qtz"
    return base if known else None


def name_of(code: str) -> str:
    return NAMES.get(code, code)
