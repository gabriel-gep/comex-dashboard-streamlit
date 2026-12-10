"""
census_trade_client.py

Cliente para a Census Bureau International Trade API -- usado
especificamente para trazer dados de MODO DE TRANSPORTE (Aéreo, Marítimo,
Terrestre), que não está disponível na API do DataWeb.

Documentação oficial:
https://www.census.gov/data/developers/data-sets/international-trade.html
Cadastro de chave (gratuita, aparentemente permanente):
https://api.census.gov/data/key_signup.html

Lógica validada manualmente via Postman:
- CNT_VAL_MO (marítimo containerizado) é sempre igual a VES_VAL_MO --
  subconjunto do marítimo, não usado.
- Terrestre = GEN_VAL_MO - AIR_VAL_MO - VES_VAL_MO (nunca negativo nos
  testes feitos com dois produtos/meses diferentes).
- CTY_CODE e DISTRICT usam exatamente os mesmos códigos Schedule C/D já
  usados no dataweb_client.py (confirmado empiricamente: Canadá=1220,
  México=2010, distrito de Nova York=10 etc.) -- por isso os filtros de
  país/via aqui reaproveitam COUNTRY_CODES/DISTRICT_CODES do outro módulo.
"""

from __future__ import annotations

from typing import Optional

import pandas as pd
import requests

BASE_URL = "https://api.census.gov/data/timeseries/intltrade/imports/hs"
BASE_URL_EXPORT = "https://api.census.gov/data/timeseries/intltrade/exports/hs"

FIELDS_EXPORT = [
    "E_COMMODITY",
    "E_COMMODITY_SDESC",
    "DISTRICT",
    "DIST_NAME",
    "CTY_CODE",
    "CTY_NAME",
    "ALL_VAL_MO",
    "AIR_VAL_MO",
    "VES_VAL_MO",
]

FIELDS = [
    "I_COMMODITY",
    "I_COMMODITY_SDESC",
    "DISTRICT",
    "DIST_NAME",
    "CTY_CODE",
    "CTY_NAME",
    "GEN_VAL_MO",
    "AIR_VAL_MO",
    "VES_VAL_MO",
]

_COMM_LVL_BY_LENGTH = {2: "HS2", 4: "HS4", 6: "HS6", 10: "HS10"}


def _inferir_comm_lvl(hts_code: str) -> Optional[str]:
    return _COMM_LVL_BY_LENGTH.get(len(hts_code))


def _time_param(year_start: str, year_end: str) -> str:
    return f"from {year_start}-01 to {year_end}-12"


def fetch_mode_of_transport(
    hts_code: str,
    year_start: str,
    year_end: str,
    api_key: str,
    comm_lvl: Optional[str] = None,
    district_codes: Optional[list[str]] = None,
    country_codes: Optional[list[str]] = None,
    timeout: int = 30,
    fluxo: str = "import",
) -> pd.DataFrame:
    """
    Busca valor de importação por modo de transporte (Aéreo, Marítimo,
    Terrestre calculado), por distrito/país e mês, para um código HTS.

    Parameters
    ----------
    district_codes : lista de códigos de distrito (Schedule D, 2 dígitos
        -- os mesmos usados em DISTRICT_CODES do dataweb_client.py) para
        filtrar. Se None/vazio, traz todos os distritos.
    country_codes : lista de códigos de país (Schedule C -- os mesmos
        usados em COUNTRY_CODES do dataweb_client.py) para filtrar. Se
        None/vazio, traz todos os países.

    Returns
    -------
    DataFrame vazio (sem erro) se a API não tiver dados (204).
    """
    # A Census API não tem nível de 8 dígitos: consulta os HTS-10 que começam
    # com o código (curinga "*") e depois soma tudo de volta no código de 8.
    exp = fluxo == "export"
    campo_com = "E_COMMODITY" if exp else "I_COMMODITY"
    campo_tot = "ALL_VAL_MO" if exp else "GEN_VAL_MO"
    agrupar_hts8 = (not exp) and len(hts_code) == 8 and comm_lvl is None
    if agrupar_hts8:
        comm_lvl = "HS10"
        codigo_api = hts_code + "*"
    else:
        codigo_api = hts_code
        if comm_lvl is None:
            comm_lvl = _inferir_comm_lvl(hts_code)

    params = {
        "get": ",".join(FIELDS_EXPORT if exp else FIELDS),
        campo_com: codigo_api,
        "time": _time_param(year_start, year_end),
        "key": api_key,
    }
    if comm_lvl:
        params["COMM_LVL"] = comm_lvl
    if district_codes:
        params["DISTRICT"] = ",".join(district_codes)
    if country_codes:
        params["CTY_CODE"] = ",".join(country_codes)

    resp = requests.get(BASE_URL_EXPORT if exp else BASE_URL, params=params, timeout=timeout)

    if resp.status_code == 204:
        return pd.DataFrame()

    resp.raise_for_status()

    raw = resp.json()
    if not raw or len(raw) < 2:
        return pd.DataFrame()

    header, *rows = raw
    df = pd.DataFrame(rows, columns=header)
    # Quando uma variável é usada tanto como campo pedido ("get") quanto
    # como filtro (predicate) -- caso de DISTRICT/CTY_CODE quando
    # district_codes/country_codes são informados -- a API "ecoa" essa
    # variável de volta como uma coluna duplicada. Mantém só a primeira
    # ocorrência (mesmo comportamento já visto com I_COMMODITY).
    df = df.loc[:, ~df.columns.duplicated()]

    df = df[df["DISTRICT"] != "-"].copy()
    if "CTY_CODE" in df.columns:
        df = df[df["CTY_CODE"] != "-"].copy()
    if df.empty:
        return df

    for col in [campo_tot, "AIR_VAL_MO", "VES_VAL_MO"]:
        df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0)

    df["TERRESTRE_VAL_MO"] = (
        df[campo_tot] - df["AIR_VAL_MO"] - df["VES_VAL_MO"]
    ).clip(lower=0)

    df["Ano"] = df["time"].str[:4]
    df["Mes_Num"] = df["time"].str[5:7]

    df = df.rename(columns={
        campo_com: "HTS",
        campo_com + "_SDESC": "Description",
        "DISTRICT": "District_Code",
        "DIST_NAME": "District",
        "CTY_CODE": "Country_Code",
        "CTY_NAME": "Country",
        campo_tot: "Valor Total",
        "AIR_VAL_MO": "Valor Aereo",
        "VES_VAL_MO": "Valor Maritimo",
        "TERRESTRE_VAL_MO": "Valor Terrestre",
    })

    colunas_finais = [
        "HTS", "Description", "District_Code", "District",
        "Country_Code", "Country", "Ano", "Mes_Num",
        "Valor Aereo", "Valor Maritimo", "Valor Terrestre", "Valor Total",
    ]
    colunas_presentes = [c for c in colunas_finais if c in df.columns]
    df = df[colunas_presentes]
    if agrupar_hts8:
        df = df.copy()
        df["HTS"] = hts_code
        chaves = [c for c in colunas_presentes
                  if c not in ("Description", "Valor Aereo", "Valor Maritimo",
                               "Valor Terrestre", "Valor Total")]
        df = df.groupby(chaves, as_index=False).agg(
            {"Description": "first", "Valor Aereo": "sum", "Valor Maritimo": "sum",
             "Valor Terrestre": "sum", "Valor Total": "sum"}
        )[colunas_presentes]
    return df.reset_index(drop=True)


def fetch_mode_of_transport_multi_hts(
    hts_codes: list[str],
    year_start: str,
    year_end: str,
    api_key: str,
    comm_lvl: Optional[str] = None,
    district_codes: Optional[list[str]] = None,
    country_codes: Optional[list[str]] = None,
    fluxo: str = "import",
) -> pd.DataFrame:
    """
    Mesma coisa que fetch_mode_of_transport, mas para vários HTS de uma
    vez (concatena os resultados; HTS sem dados são ignorados).
    """
    partes = []
    for hts in hts_codes:
        df_hts = fetch_mode_of_transport(
            hts, year_start, year_end, api_key, comm_lvl,
            district_codes=district_codes, country_codes=country_codes,
            fluxo=fluxo,
        )
        if not df_hts.empty:
            partes.append(df_hts)

    if not partes:
        return pd.DataFrame()
    return pd.concat(partes, ignore_index=True)
