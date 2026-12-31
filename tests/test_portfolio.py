"""
Tests for the Nordnet holdings import. The exports here are synthetic (made-up
names and numbers) in Nordnet's format: UTF-16, tab-separated, decimal commas.
"""

import pandas as pd
import pytest
from click.testing import CliRunner

from src.cli import cli
from src.portfolio import (
    PORTFOLIO_COLUMNS,
    account_from_filename,
    combine_holdings,
    load_ticker_map,
    read_nordnet_holdings,
)

HEADER = (
    "Navn\tValuta\tAntall\tGAV\tI dag %\tSiste kurs\tBelåningsverdi\tVerdi\tVerdi NOK"
    "\tAvkast. %\tAvkast. NOK"
)


def _export(tmp_path, account, rows):
    path = tmp_path / f"aksjelister_konto-{account}_1.1.2026.csv"
    lines = [HEADER] + ["\t".join(row) for row in rows]
    path.write_text("\n".join(lines) + "\n", encoding="utf-16")
    return path


@pytest.fixture
def exports(tmp_path):
    first = _export(
        tmp_path,
        "11110000",
        [
            [
                "Example Energy",
                "NOK",
                "350",
                "31,3429",
                "0",
                "51,1",
                "0",
                "17885",
                "17885",
                "1",
                "1",
            ],
            [
                "Sample Bank",
                "NOK",
                "24",
                "213,2583",
                "0",
                "220,4",
                "0",
                "5289,6",
                "5289,6",
                "1",
                "1",
            ],
        ],
    )
    second = _export(
        tmp_path,
        "22220000",
        [
            ["Test Corp", "USD", "12", "83,1833", "0", "71,14", "0", "853,68", "8107,89", "1", "1"],
            ["Sample Bank", "NOK", "5", "1 198,56", "0", "220,4", "0", "1102", "1102", "1", "1"],
        ],
    )
    return first, second


def test_reads_nordnet_export(exports):
    holdings = read_nordnet_holdings(exports[0])

    assert list(holdings["name"]) == ["Example Energy", "Sample Bank"]
    assert holdings.loc[0, "shares"] == 350
    assert holdings.loc[0, "cost_basis"] == pytest.approx(31.3429)
    assert set(holdings["account"]) == {"11110000"}  # from the file name


def test_thousands_separator_and_label(exports):
    holdings = read_nordnet_holdings(exports[1], account="AF")
    assert holdings.loc[1, "cost_basis"] == pytest.approx(1198.56)
    assert set(holdings["account"]) == {"AF"}


def test_combines_accounts_and_reports_unmapped(exports):
    ticker_map = {"Example Energy": "EXE.OL", "Sample Bank": "SMB.OL"}

    holdings, unmapped = combine_holdings([(p, None) for p in exports], ticker_map)

    assert list(holdings.columns) == PORTFOLIO_COLUMNS
    assert len(holdings) == 4  # the same instrument in two accounts stays two rows
    assert (holdings["ticker"] == "SMB.OL").sum() == 2
    assert unmapped == ["Test Corp"]


def test_reads_2026_export_layout(tmp_path):
    # "Beholdningstabell" export: the name column is "Handel", the account
    # number follows "kontono." in the file name
    header = [
        "Handel",
        "Valuta",
        "Antall",
        "GAV",
        "% i dag",
        "siste kurs",
        "Belåningsverdi",
        "Verdi NOK",
        "Avkast.",
        "Avkast.\xa0NOK",
    ]
    row = ["Example Energy", "NOK", "1\xa0200", "31,5", "0", "51,1", "0", "61320", "1", "1"]
    path = tmp_path / "Beholdningstabell eksport, kontono. 33330000, 22.10.2026.csv"
    path.write_text("\t".join(header) + "\n" + "\t".join(row) + "\n", encoding="utf-16")

    holdings = read_nordnet_holdings(path)

    assert list(holdings["name"]) == ["Example Energy"]
    assert holdings.loc[0, "shares"] == 1200
    assert holdings.loc[0, "cost_basis"] == pytest.approx(31.5)
    assert set(holdings["account"]) == {"33330000"}


def test_account_from_filename():
    assert account_from_filename("aksjelister_konto-11110000_1.1.2026.csv") == "11110000"
    assert (
        account_from_filename("Beholdningstabell eksport, kontono. 33330000, 22.10.2026.csv")
        == "33330000"
    )
    assert account_from_filename("holdings.csv") is None


def test_rejects_other_files(tmp_path):
    path = tmp_path / "other.csv"
    path.write_text("a\tb\n1\t2\n", encoding="utf-8")
    with pytest.raises(ValueError, match="not a Nordnet holdings export"):
        read_nordnet_holdings(path)


def test_ticker_map_file(tmp_path):
    path = tmp_path / "tickers.csv"
    path.write_text("name,ticker\nExample Energy,exe.ol\nNo Ticker,\n", encoding="utf-8")
    assert load_ticker_map(path) == {"Example Energy": "EXE.OL"}
    assert load_ticker_map(tmp_path / "missing.csv") == {}


def test_cli_import(exports, tmp_path):
    ticker_map = tmp_path / "tickers.csv"
    ticker_map.write_text("name,ticker\nExample Energy,EXE.OL\n", encoding="utf-8")
    out = tmp_path / "portfolio" / "portfolio.csv"

    result = CliRunner().invoke(
        cli,
        [
            "import-portfolio",
            *map(str, exports),
            "--map",
            str(ticker_map),
            "--out",
            str(out),
            "--label",
            "11110000=ASK",
        ],
    )

    assert result.exit_code == 0, result.output
    assert "Wrote 4 holdings from 2 account(s)" in result.output
    assert "Test Corp" in result.output  # unmapped
    written = pd.read_csv(out)
    assert set(written["account"].astype(str)) == {"ASK", "22220000"}


def test_cli_import_verify(exports, tmp_path, monkeypatch):
    # --verify looks each mapped ticker up once and flags a currency mismatch;
    # unmapped names (empty ticker) are skipped
    ticker_map = tmp_path / "tickers.csv"
    ticker_map.write_text(
        "name,ticker\nExample Energy,EXE.OL\nSample Bank,SMB.OL\n", encoding="utf-8"
    )
    infos = {
        "EXE.OL": {"name": "Example Energy ASA", "currency": "NOK"},
        "SMB.OL": {"name": "Sample Bank ASA", "currency": "USD"},
    }
    looked_up = []

    def fake_info(self, ticker, *args, **kwargs):
        looked_up.append(ticker)
        return infos[ticker]

    monkeypatch.setattr("src.cli.portfolio.DataFetcher.get_ticker_info", fake_info)

    result = CliRunner().invoke(
        cli,
        [
            "--output-dir",
            str(tmp_path / "data"),
            "import-portfolio",
            *map(str, exports),
            "--map",
            str(ticker_map),
            "--out",
            str(tmp_path / "p.csv"),
            "--verify",
        ],
    )

    assert result.exit_code == 0, result.output
    assert sorted(looked_up) == ["EXE.OL", "SMB.OL"]  # SMB.OL is in two accounts
    lines = {line.split()[0]: line for line in result.output.splitlines() if ".OL" in line}
    assert "Example Energy ASA" in lines["EXE.OL"] and "<- check" not in lines["EXE.OL"]
    assert "NOK/USD" in lines["SMB.OL"] and "<- check" in lines["SMB.OL"]


def test_nok_cost_from_the_2026_export_with_its_non_breaking_space(tmp_path):
    # "Avkast.\u00a0NOK" as Nordnet writes it: the cost in NOK is the value less the return
    header = "Handel\tValuta\tAntall\tGAV\tVerdi NOK\tAvkast.\tAvkast.\u00a0NOK"
    row = "Test Corp\tUSD\t10\t50,25\t4 500,5\t-18,2\t-1 000,5"
    path = tmp_path / "Beholdningstabell eksport, kontono. 33330000, 2026-12-16.csv"
    path.write_text(f"{header}\n{row}\n", encoding="utf-16")
    holdings = read_nordnet_holdings(path, account="AF")
    assert holdings.loc[0, "cost_nok"] == pytest.approx((4500.5 + 1000.5) / 10, abs=1e-4)
    assert holdings.loc[0, "cost_basis"] == pytest.approx(50.25)


def test_an_export_without_nok_columns_leaves_the_nok_cost_blank(tmp_path):
    path = tmp_path / "aksjelister_konto-44440000_1.1.2026.csv"
    path.write_text("Navn\tValuta\tAntall\tGAV\nTest Corp\tUSD\t10\t50,25\n", encoding="utf-16")
    assert pd.isna(read_nordnet_holdings(path).loc[0, "cost_nok"])


# ==================== Nordnet's transaction export ====================

TX_HEADER = (
    "Id\tBokføringsdag\tHandelsdag\tOppgjørsdag\tPortefølje\tTransaksjonstype\tVerdipapir"
    "\tISIN\tAntall\tKurs\tRente\tTotale Avgifter\tValuta\tBeløp\tValuta\tKjøpsverdi"
    "\tValuta\tResultat\tValuta\tTotalt antall\tSaldo\tVekslingskurs\tTransaksjonstekst"
)


def _tx_row(day, kind, amount="", name="", isin="", shares="", price="", rate=""):
    cells = [""] * 23
    cells[0], cells[1], cells[2], cells[3] = "1", day, day, day
    cells[4], cells[5], cells[6], cells[7] = "33330000", kind, name, isin
    cells[8], cells[9], cells[13], cells[14] = shares, price, amount, "NOK" if amount else ""
    cells[21] = rate
    return "\t".join(cells)


def _tx_export(tmp_path, rows):
    path = tmp_path / "transactions-and-notes-export.csv"
    path.write_text("\n".join([TX_HEADER, *rows]) + "\n", encoding="utf-16")
    return path


ISINS = {"XX0000000001": "OLD", "XX0000000002": "NEW", "XX0000000003": "TRF.OL"}


def test_reads_the_transaction_export(tmp_path):
    from src.portfolio.nordnet import read_nordnet_transactions
    from src.portfolio.performance import BUY, DEPOSIT, DIVIDEND, FEE, SELL, TAX, WITHDRAWAL

    path = _tx_export(
        tmp_path,
        [
            # newest first, like Nordnet; the parser sorts by trade date
            _tx_row("2025-03-03", "UTTAK INTERNT", "-500"),
            _tx_row("2025-02-03", "PLATTFORMAVGIFT", "-0,5"),
            _tx_row("2025-02-03", "KUPONGSKATT", "-3", "Old Corp", "XX0000000001", "10"),
            _tx_row("2025-02-03", "UTBYTTE", "20", "Old Corp", "XX0000000001", "10", "2"),
            _tx_row("2025-01-20", "SALG", "1 100,5", "Old Corp", "XX0000000001", "4", "275"),
            _tx_row("2025-01-10", "INNLEGG OVERFØRING", "0", "Moved", "XX0000000003", "5", "40"),
            _tx_row("2025-01-06", "KJØPT", "-2 049", "Old Corp", "XX0000000001", "10", "200"),
            _tx_row("2025-01-06", "Overføring via Trustly", "3000"),
            _tx_row("2025-01-06", "KJØPT", "-99", "Mystery", "XX0000000009", "1", "99"),
        ],
    )
    ledger, unmapped = read_nordnet_transactions(path, ISINS, {"33330000": "AF"})
    assert unmapped == {"XX0000000009": "Mystery"}
    assert {t.account for t in ledger} == {"AF"}
    assert [t.day.isoformat() for t in ledger] == sorted(t.day.isoformat() for t in ledger)
    kinds = [(t.kind, t.amount, t.ticker, t.shares) for t in ledger]
    assert (DEPOSIT, 3000.0, None, 0.0) in kinds
    assert (BUY, -2049.0, "OLD", 10.0) in kinds
    assert (BUY, -99.0, "ISIN XX0000000009", 1.0) in kinds
    assert (SELL, 1100.5, "OLD", -4.0) in kinds
    assert (DIVIDEND, 20.0, "OLD", 0.0) in kinds
    assert (TAX, -3.0, "OLD", 0.0) in kinds
    assert (FEE, -0.5, None, 0.0) in kinds
    assert (WITHDRAWAL, -500.0, None, 0.0) in kinds
    # Shares moved in from another account: a deposit at their value, then a buy
    assert (DEPOSIT, 200.0, None, 0.0) in kinds
    assert (BUY, -200.0, "TRF.OL", 5.0) in kinds


def test_a_split_is_folded_into_the_earlier_share_counts(tmp_path):
    from src.portfolio.nordnet import read_nordnet_transactions

    isins = {"XX0000000001": "AMC", "XX0000000002": "AMC", "XX0000000004": "XOM2"}
    path = _tx_export(
        tmp_path,
        [
            _tx_row("2025-01-06", "KJØPT", "-1000", "AMC.OLD", "XX0000000001", "50", "20"),
            _tx_row("2025-02-03", "SPLITT UTTAK VP", "", "AMC.OLD", "XX0000000001", "50"),
            _tx_row("2025-02-03", "SPLITT INNLEGG VP", "", "AMC", "XX0000000002", "10"),
            _tx_row("2025-02-04", "SLETTING DESIM. UTTA", "", "AMC", "XX0000000002", "0,5"),
            _tx_row("2025-02-04", "SLETTING DESIM. LIKV", "45", "AMC", "XX0000000002", "0,5"),
            _tx_row("2025-03-03", "BYTTE UTTAK VP", "", "X", "XX0000000004", "3"),
            _tx_row("2025-03-03", "BYTTE INNLEGG VP", "", "X", "XX0000000004", "3"),
        ],
    )
    ledger, _ = read_nordnet_transactions(path, isins)
    amc = [t for t in ledger if t.ticker == "AMC"]
    assert [t.shares for t in amc] == [10.0, -0.5, 0.0]  # 50 old = 10 new; the split lines go
    assert sum(t.amount for t in amc) == pytest.approx(-1000.0 + 45.0)
    assert sum(t.shares for t in ledger if t.ticker == "XOM2") == 0.0  # an exchange nets out


def test_a_takeover_a_spin_off_and_a_transfer_out(tmp_path):
    from src.portfolio.nordnet import read_nordnet_transactions
    from src.portfolio.performance import BUY, FEE, SELL, TAX, WITHDRAWAL

    isins = {"XX0000000005": "TGT.OL", "XX0000000006": "BUYER", "XX0000000007": "SPIN.OL"}
    path = _tx_export(
        tmp_path,
        [
            _tx_row("2025-01-06", "KJØPT", "-1000", "Target", "XX0000000005", "10", "100"),
            # Taken over: the shares go, the buyer's shares and some cash come in
            _tx_row("2025-03-03", "INNLØSN. UTTAK VP", "600", "Target", "XX0000000005", "10", "60"),
            _tx_row("2025-03-03", "UTSKILLING FISJON IN", "0", "Buyer", "XX0000000006", "4", "150"),
            _tx_row("2025-03-03", "INNL. VP LIKVID", "600", "Target", "XX0000000005", "10", "60"),
            _tx_row("2025-04-01", "UTSKILLING FISJON IN", "0", "Spun", "XX0000000007", "2"),
            _tx_row("2025-05-02", "TYSK SOLI SKATT UTBY", "-1,5", "Buyer", "XX0000000006", "4"),
            _tx_row("2025-05-02", "PLATTFORMAVG KORR", "2"),
            # Shares sent to your other account: a sale at their value, then a withdrawal
            _tx_row("2025-06-02", "UTTAK VP", "0", "Buyer", "XX0000000006", "4", "160"),
        ],
    )
    ledger, _ = read_nordnet_transactions(path, isins)
    kinds = [(t.kind, t.amount, t.ticker, t.shares) for t in ledger]
    assert sum(t.shares for t in ledger if t.ticker == "TGT.OL") == 0.0
    assert (SELL, 600.0, "TGT.OL", 0.0) in kinds  # the cash once, from INNL. VP LIKVID
    assert (BUY, 0.0, "SPIN.OL", 2.0) in kinds
    assert (TAX, -1.5, "BUYER", 0.0) in kinds
    assert (FEE, 2.0, None, 0.0) in kinds
    assert (SELL, 640.0, "BUYER", -4.0) in kinds
    assert (WITHDRAWAL, -640.0, None, 0.0) in kinds
    assert sum(t.shares for t in ledger if t.ticker == "BUYER") == 0.0
    assert sum(t.amount for t in ledger) == pytest.approx(-1000 + 600 - 1.5 + 2)


def test_an_unknown_transaction_type_is_refused(tmp_path):
    from src.portfolio.nordnet import read_nordnet_transactions

    path = _tx_export(tmp_path, [_tx_row("2025-01-06", "NOE NYTT", "1")])
    with pytest.raises(ValueError, match="NOE NYTT"):
        read_nordnet_transactions(path, {})


def test_a_holdings_export_is_not_a_transaction_export(exports):
    from src.portfolio.nordnet import read_nordnet_transactions

    with pytest.raises(ValueError, match="not a Nordnet transaction export"):
        read_nordnet_transactions(exports[0], {})


def test_cli_performance(fake_market, price_factory, tmp_path):
    for i, symbol in enumerate(("OLD", "ACWI", "OSEBX.OL", "USDNOK=X")):
        fake_market.price_overrides[symbol] = price_factory(symbol, days=400, seed=i)
    fake_market.price_overrides["USDNOK=X"]["Close"] = 10.0
    fake_market.price_overrides["OLD"]["Close"] = 200.0  # USD; 2000 NOK as traded below
    path = _tx_export(
        tmp_path,
        [
            _tx_row("2025-09-01", "INNSKUDD", "5000"),
            _tx_row("2025-09-01", "KJØPT", "-4000", "Old Corp", "XX0000000001", "2", "200"),
        ],
    )
    isins = tmp_path / "isins.csv"
    isins.write_text("isin,ticker\nXX0000000001,OLD\n", encoding="utf-8")
    result = CliRunner().invoke(
        cli,
        [
            "--output-dir",
            str(tmp_path / "data"),
            "performance",
            str(path),
            "--map",
            str(isins),
            "--label",
            "33330000=AF",
            "--targets",
            str(tmp_path / "targets.toml"),
            "--json",
        ],
    )
    assert result.exit_code == 0, result.output
    data = __import__("json").loads(result.output)
    (af,) = data["results"]
    assert af["label"] == "AF" and af["deposits"] == 5000.0
    assert {b["name"] for b in af["benchmarks"]} == {"World (ACWI)", "Oslo (OSEBX)"}
    assert data["price_failures"] == {} and af["missing_prices"] == []
    assert data["trade_priced"] == {} and data["benchmark_failures"] == {}

    text = CliRunner().invoke(
        cli,
        [
            "--output-dir",
            str(tmp_path / "data"),
            "performance",
            str(path),
            "--map",
            str(isins),
            "--targets",
            str(tmp_path / "targets.toml"),
        ],
    )
    assert text.exit_code == 0, text.output
    assert "PERFORMANCE" in text.output and "The same money in a benchmark" in text.output
    assert "INCOMPLETE" not in text.output
