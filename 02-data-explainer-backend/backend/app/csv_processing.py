"""
CSV ingestion pipeline: validation -> parsing -> column profiling.

Implements the edge cases from PRD section 7:
  1  empty CSV                      -> CSVValidationError
  3  non-CSV content                -> CSVValidationError
  4  malformed rows                 -> best-effort parse + data_quality flag
  5  all-categorical columns        -> handled in insight_engine, not here
  6  single column                  -> handled in insight_engine, not here
  7  extremely wide file (500+ cols)-> truncate to top-N informative columns
  8  duplicate column headers       -> auto-suffix (_2, _3, ...)
  9  mixed types in a column        -> classify as text + non_numeric_ratio
  14 non-English headers/content    -> UTF-8 handled by encoding detection
  15 single row                     -> handled in insight_engine, not here
  16 non-UTF-8 encoding             -> chardet auto-detect + warning
"""
from __future__ import annotations

import io
from dataclasses import dataclass, field

import pandas as pd

from app.config import get_settings

settings = get_settings()


class CSVValidationError(Exception):
    """Raised for unrecoverable CSV problems; caught by the router and
    surfaced as a 400 response with a clear, user-facing message."""

    def __init__(self, message: str, code: str = "invalid_csv"):
        super().__init__(message)
        self.message = message
        self.code = code


@dataclass
class ParseResult:
    df: pd.DataFrame
    encoding_used: str
    encoding_warning: str | None = None
    malformed_row_count: int = 0
    duplicate_headers_renamed: list[str] = field(default_factory=list)
    truncated_columns: bool = False
    total_column_count: int = 0


def _detect_encoding(raw: bytes) -> tuple[str, str | None]:
    """Best-effort encoding detection. Tries UTF-8 first (the common case),
    then falls back to chardet, then latin-1 as a last resort."""
    try:
        raw.decode("utf-8")
        return "utf-8", None
    except UnicodeDecodeError:
        pass

    try:
        import chardet

        result = chardet.detect(raw)
        encoding = result.get("encoding") or "latin-1"
        confidence = result.get("confidence") or 0.0
        try:
            raw.decode(encoding)
            warning = (
                f"File was not valid UTF-8; auto-detected {encoding} "
                f"(confidence {confidence:.0%}). Some characters may have "
                f"been converted."
            )
            return encoding, warning
        except (UnicodeDecodeError, LookupError):
            pass
    except ImportError:
        pass

    # Last resort: latin-1 never raises (maps every byte to a code point).
    return (
        "latin-1",
        "File encoding could not be reliably detected; decoded as Latin-1. "
        "Some characters may display incorrectly.",
    )


def _rename_duplicate_headers(columns: list[str]) -> tuple[list[str], list[str]]:
    seen: dict[str, int] = {}
    renamed: list[str] = []
    changed: list[str] = []
    for col in columns:
        name = str(col).strip() or "column"
        if name not in seen:
            seen[name] = 1
            renamed.append(name)
        else:
            seen[name] += 1
            new_name = f"{name}_{seen[name]}"
            renamed.append(new_name)
            changed.append(new_name)
    return renamed, changed


def validate_and_parse_csv(raw: bytes, filename: str) -> ParseResult:
    if not filename.lower().endswith((".csv", ".tsv")):
        raise CSVValidationError(
            "Only .csv and .tsv files are supported in this release.",
            code="unsupported_format",
        )

    if len(raw) == 0:
        raise CSVValidationError(
            "This file has no data rows to analyze.", code="empty_file"
        )

    encoding, encoding_warning = _detect_encoding(raw)
    sep = "\t" if filename.lower().endswith(".tsv") else ","

    # Peek at the raw header row ourselves before handing off to pandas.
    # pandas' own CSV reader silently disambiguates duplicate column names
    # (e.g. "revenue" -> "revenue.1") before we ever see them, which doesn't
    # match the PRD's specified "revenue", "revenue_2" suffix format (edge
    # case #8). Reading the header via csv.reader lets us compute the
    # intended names ourselves and force them onto the parsed frame below.
    import csv as _csv

    try:
        first_line = raw.decode(encoding).splitlines()[0]
        raw_header = next(_csv.reader([first_line], delimiter=sep))
    except (IndexError, StopIteration, UnicodeDecodeError):
        raw_header = None

    malformed_row_count = 0
    try:
        df = pd.read_csv(
            io.BytesIO(raw),
            sep=sep,
            encoding=encoding,
            engine="python",
            on_bad_lines="warn",
        )
    except UnicodeDecodeError as exc:
        raise CSVValidationError(
            "This file could not be decoded as text. Please confirm it is "
            "a valid CSV/TSV export.",
            code="decode_error",
        ) from exc
    except pd.errors.EmptyDataError as exc:
        raise CSVValidationError(
            "This file has no data rows to analyze.", code="empty_file"
        ) from exc
    except pd.errors.ParserError:
        # Fall back to a lenient parser that skips broken rows entirely,
        # so we can still deliver a best-effort analysis (edge case #4).
        try:
            df = pd.read_csv(
                io.BytesIO(raw),
                sep=sep,
                encoding=encoding,
                engine="python",
                on_bad_lines="skip",
            )
            malformed_row_count = -1  # unknown exact count; flagged generically
        except Exception as exc2:
            raise CSVValidationError(
                "This file could not be parsed as a valid CSV. Please check "
                "for inconsistent column counts or corrupted rows.",
                code="parse_error",
            ) from exc2

    if df.shape[1] == 0:
        raise CSVValidationError(
            "No columns could be detected in this file.", code="no_columns"
        )

    if df.shape[0] == 0:
        raise CSVValidationError(
            "This file has no data rows to analyze.", code="empty_file"
        )

    # Edge case #8: duplicate column headers -> auto-suffix with our own
    # "_2", "_3", ... convention. Prefer the raw header row we parsed above;
    # fall back to df.columns (already pandas-mangled) if that peek failed
    # for any reason, e.g. an unusual dialect.
    header_source = (
        raw_header if raw_header is not None and len(raw_header) == df.shape[1] else list(df.columns)
    )
    new_columns, renamed = _rename_duplicate_headers(header_source)
    df.columns = new_columns

    total_column_count = df.shape[1]
    truncated = False

    # Edge case #7: extremely wide files -> keep only the most "informative"
    # columns, ranked by normalized uniqueness (unique_count / row_count),
    # which tends to surface IDs, dates, and high-variance numeric columns
    # while dropping constant or near-constant columns first.
    if total_column_count > settings.MAX_PROFILED_COLUMNS:
        scores = {}
        n_rows = max(len(df), 1)
        for col in df.columns:
            try:
                uniqueness = df[col].nunique(dropna=True) / n_rows
            except TypeError:
                uniqueness = 0.0
            scores[col] = uniqueness
        top_columns = sorted(scores, key=scores.get, reverse=True)[
            : settings.MAX_PROFILED_COLUMNS
        ]
        df = df[top_columns]
        truncated = True

    return ParseResult(
        df=df,
        encoding_used=encoding,
        encoding_warning=encoding_warning,
        malformed_row_count=malformed_row_count,
        duplicate_headers_renamed=renamed,
        truncated_columns=truncated,
        total_column_count=total_column_count,
    )


# ---------------------------------------------------------------------------
# Column profiling
# ---------------------------------------------------------------------------

def _infer_column_type(series: pd.Series) -> tuple[str, float | None]:
    """Returns (inferred_type, non_numeric_ratio). non_numeric_ratio is only
    populated for columns classified as 'text' due to mixed content
    (edge case #9)."""
    non_null = series.dropna()
    if non_null.empty:
        return "text", None

    if pd.api.types.is_bool_dtype(series):
        return "boolean", None

    if pd.api.types.is_numeric_dtype(series):
        return "numeric", None

    # Try boolean-as-string
    lowered = non_null.astype(str).str.strip().str.lower()
    if set(lowered.unique()).issubset({"true", "false", "yes", "no", "0", "1"}):
        return "boolean", None

    # Try datetime
    try:
        parsed_dt = pd.to_datetime(non_null, errors="coerce", format=None)
        if parsed_dt.notna().mean() > 0.85:
            return "datetime", None
    except (ValueError, TypeError):
        pass

    # Try numeric coercion (mixed numeric/text -> edge case #9)
    coerced = pd.to_numeric(non_null, errors="coerce")
    numeric_ratio = coerced.notna().mean()
    if numeric_ratio == 1.0:
        return "numeric", None
    if numeric_ratio >= 0.6:
        # Majority numeric but some non-numeric entries (e.g. "N/A", "unknown")
        non_numeric_ratio = round(1 - numeric_ratio, 4)
        return "text", non_numeric_ratio

    # Categorical vs free text: low cardinality relative to row count => categorical
    uniqueness_ratio = non_null.nunique() / max(len(non_null), 1)
    if uniqueness_ratio <= 0.5 or non_null.nunique() <= 50:
        return "categorical", None
    return "text", None


def profile_dataframe(df: pd.DataFrame) -> list[dict]:
    """Compute a ColumnProfile-shaped dict for every column."""
    profiles = []
    n_rows = len(df)
    for col in df.columns:
        series = df[col]
        inferred_type, non_numeric_ratio = _infer_column_type(series)
        null_count = int(series.isna().sum())
        unique_count = int(series.nunique(dropna=True))

        min_v = max_v = mean_v = std_v = None
        top_values: list[dict] = []

        if inferred_type == "numeric":
            numeric_series = pd.to_numeric(series, errors="coerce").dropna()
            if not numeric_series.empty:
                min_v = float(numeric_series.min())
                max_v = float(numeric_series.max())
                mean_v = float(numeric_series.mean())
                std_v = float(numeric_series.std()) if len(numeric_series) > 1 else 0.0
        elif inferred_type in ("categorical", "boolean", "text"):
            counts = series.astype(str).value_counts().head(10)
            top_values = [
                {"value": str(k), "count": int(v)} for k, v in counts.items()
            ]
        elif inferred_type == "datetime":
            parsed = pd.to_datetime(series, errors="coerce")
            valid = parsed.dropna()
            if not valid.empty:
                min_v = valid.min().timestamp()
                max_v = valid.max().timestamp()

        profiles.append(
            {
                "column_name": str(col),
                "inferred_type": inferred_type,
                "null_count": null_count,
                "unique_count": unique_count,
                "min": min_v,
                "max": max_v,
                "mean": mean_v,
                "std_dev": std_v,
                "top_values": top_values,
                "non_numeric_ratio": non_numeric_ratio,
                "row_count_considered": n_rows,
            }
        )
    return profiles
