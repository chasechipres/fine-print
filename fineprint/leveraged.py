"""Leveraged and inverse funds: which stock each single-stock fund tracks, so a fund on a blocked stock is blocked too, and
the index and sector ones, which have no company news to read. Only funds listed here are treated as leveraged: add one
only after checking its prospectus name (issuer, "2x Long <TICKER> Daily").
"""

FUNDS = {  # fund -> (underlying, daily leverage)
    "NVDL": ("NVDA", 2),   # GraniteShares 2x Long NVDA Daily
    "TSLL": ("TSLA", 2),   # Direxion Daily TSLA Bull 2X
    "MSTU": ("MSTR", 2),   # T-Rex 2X Long MSTR Daily Target
    "TSMX": ("TSM", 2),    # Direxion Daily TSM Bull 2X
    "NBIL": ("NBIS", 2),   # GraniteShares 2x Long NBIS Daily
    "CRWG": ("CRWV", 2),   # Leverage Shares 2X Long CRWV Daily
    "AMDL": ("AMD", 2),    # GraniteShares 2x Long AMD Daily
    "GMEU": ("GME", 2),    # T-REX 2X Long GME Daily Target
    "METU": ("META", 2),   # Direxion Daily META Bull 2X
    "FBL": ("META", 2),    # GraniteShares 2x Long META Daily
    "GGLL": ("GOOGL", 2),  # Direxion Daily GOOGL Bull 2X
    "AMZU": ("AMZN", 2),   # Direxion Daily AMZN Bull 2X
    "HOOX": ("HOOD", 2),   # Defiance Daily Target 2X Long HOOD
    "HOOG": ("HOOD", 2),   # Leverage Shares 2X Long HOOD Daily
    "OKLL": ("OKLO", 2),   # Defiance Daily Target 2x Long OKLO
    "SMCX": ("SMCI", 2),   # Defiance Daily Target 2X Long SMCI
    "SMCL": ("SMCI", 2),   # GraniteShares 2x Long SMCI Daily
    "MUU": ("MU", 2),      # Direxion Daily MU Bull 2X
    "SOFX": ("SOFI", 2),   # Defiance Daily Target 2X Long SOFI
    "ARMG": ("ARM", 2),    # Leverage Shares 2X Long ARM Daily
    "HIMZ": ("HIMS", 2),   # Defiance Daily Target 2X Long HIMS
    "DLLL": ("DELL", 2),   # GraniteShares 2x Long DELL Daily
    "ORCX": ("ORCL", 2),   # Defiance Daily Target 2X Long ORCL
    "ORCU": ("ORCL", 2),   # Direxion Daily ORCL Bull 2X
    "ASTX": ("ASTS", 2),   # Tradr 2X Long ASTS Daily
    "CIFU": ("CIFR", 2),   # T-REX 2X Long CIFR Daily Target
    "CRWU": ("CRWV", 2),   # T-REX 2X Long CRWV Daily Target
    "ONDL": ("ONDS", 2),   # Defiance Daily Target 2X Long ONDS
    # inverse: a bearish read on the stock without shorting (the account can't short)
    "NVD": ("NVDA", -2),   # GraniteShares 2x Short NVDA Daily
    "NVDQ": ("NVDA", -2),  # T-Rex 2X Inverse NVIDIA Daily Target
    "TSLQ": ("TSLA", -2),  # Tradr 2X Short TSLA Daily
    "TSLZ": ("TSLA", -2),  # T-Rex 2X Inverse Tesla Daily Target
    "MSTZ": ("MSTR", -2),  # T-Rex 2X Inverse MSTR Daily Target
    "NBIZ": ("NBIS", -2),  # Tradr 2X Short NBIS Daily
    "SMCZ": ("SMCI", -2),  # Defiance Daily Target 2X Short SMCI
    "NVDD": ("NVDA", -1),  # Direxion Daily NVDA Bear 1X
    "TSLS": ("TSLA", -1),  # Direxion Daily TSLA Bear 1X
    "TSMZ": ("TSM", -1),   # Direxion Daily TSM Bear 1X
    "AMDD": ("AMD", -1),   # Direxion Daily AMD Bear 1X
    "METD": ("META", -1),  # Direxion Daily META Bear 1X
    "GGLS": ("GOOGL", -1),  # Direxion Daily GOOGL Bear 1X
    "AMZD": ("AMZN", -1),  # Direxion Daily AMZN Bear 1X
    "MUD": ("MU", -1),     # Direxion Daily MU Bear 1X
}
# Leveraged and inverse funds on an index, a sector, a commodity or a currency: no company news to read, so the scan
# drops them (scan.py).
INDEX_FUNDS = frozenset((
    # US
    "SPXL SPXS UPRO SPXU SSO SDS SH TQQQ SQQQ QLD QID PSQ UDOW SDOW DDM DXD DOG TNA TZA URTY SRTY UWM TWM RWM "
    "MIDU "
    # tech, health
    "SOXL SOXS USD SSG TECL TECS ROM REW FNGU FNGD BULZ BERZ WEBL WEBS HIBL HIBS LABU LABD BIB BIS CURE RXL "
    # sectors
    "FAS FAZ UYG SKF DPST BNKU BNKD ERX ERY DIG DUG GUSH DRIP NRGU NRGD OILU OILD UTSL TPOR DUSL DFEN NAIL RETL "
    # property, metals, energy
    "DRN DRV URE SRS NUGT DUST JNUG JDST GDXU GDXD UYM SMN UCO SCO BOIL KOLD AGQ ZSL UGL GLL "
    # countries
    "YINN YANG CWEB CHAU FXP XPP KORU EDC EDZ EUM EEV EURL INDL BRZU MEXX "
    # bonds, currencies, volatility, crypto
    "TMF TMV TBT TBF UBT TYD TYO YCS EUO UVXY SVXY BITX BITU SBIT BITI ETHU ETHT ETHD "
).split())


def underlying(symbol: str) -> tuple[str, int] | None:
    """The (stock, leverage) a listed leveraged fund tracks, or None when `symbol` isn't one."""
    return FUNDS.get(symbol.upper())


def is_fund(symbol: str) -> bool:
    """Whether `symbol` is a listed leveraged or inverse fund, on a stock or on an index."""
    return symbol.upper() in FUNDS or symbol.upper() in INDEX_FUNDS
