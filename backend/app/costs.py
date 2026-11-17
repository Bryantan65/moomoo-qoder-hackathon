from __future__ import annotations

from dataclasses import asdict, dataclass, replace

# Moomoo Financial Inc. US fee schedule, updated 2026-10-01.
# https://www.moomoo.com/us/support/topic4_66 (fetched 2026-11-17). See DECISIONS.md §5.
MOOMOO_RETAIL_SOURCE = "moomoo US fee schedule (updated 2026-10-01), moomoo.com/us/support/topic4_66"

# Moomoo SG paper-trading competition schedule (US Stock Paper Trading Master Challenge).
# https://www.moomoo.com/sg/support/topic5_1173 (fetched 2026-11-17), section 6.9 "Fees: a. Stocks":
# "Commission: USD 0 / Platform fee: USD 0.99 per order / Transaction activity fee: USD 0.000166 per
# share, capped at USD 8.30 (applies to sell orders only)". The Qoder challenge announcement does not
# publish its own fee table, so this is the closest evidenced paper-account schedule. See DECISIONS.md §5.
MOOMOO_PAPER_COMPETITION_SOURCE = (
    "moomoo SG paper-trading competition rules, moomoo.com/sg/support/topic5_1173 §6.9 (fetched 2026-11-17)"
)


@dataclass(frozen=True)
class CostModel:
    """Per-fill cost model. Broker fees are evidenced; slippage is a labelled research assumption."""

    model_id: str
    label: str
    provenance: str
    platform_fee_per_order: float = 0.0
    commission_per_share: float = 0.0
    sec_fee_rate: float = 0.0000206      # sells only, on notional
    sec_fee_min: float = 0.01            # per sell trade
    taf_per_share: float = 0.0           # sells only
    taf_cap: float | None = None         # per-order cap
    cat_per_share: float = 0.000003      # both sides, NMS stocks
    slippage_per_share: float = 0.001    # assumption, not a broker fee

    def fees(self, qty: float, price: float, is_buy: bool) -> float:
        qty = abs(float(qty))
        notional = qty * abs(float(price))
        total = self.platform_fee_per_order + qty * self.commission_per_share + qty * self.cat_per_share
        if not is_buy:
            taf = qty * self.taf_per_share
            if self.taf_cap is not None:
                taf = min(taf, self.taf_cap)
            total += taf
            if notional > 0:
                total += max(self.sec_fee_min, self.sec_fee_rate * notional)
        return total

    def fill_price(self, price: float, is_buy: bool) -> float:
        return price + self.slippage_per_share if is_buy else price - self.slippage_per_share

    def to_dict(self) -> dict:
        return asdict(self)


MODELS = {
    "moomoo_us_retail_2026_10": CostModel(
        model_id="moomoo_us_retail_2026_10",
        label="Moomoo US retail fees + $0.001/share slippage assumption",
        provenance=MOOMOO_RETAIL_SOURCE,
    ),
    # Paper-competition schedule: flat $0.99 per order instead of the retail SEC fee, sell-side TAF capped.
    "moomoo_paper_competition_2026_11": CostModel(
        model_id="moomoo_paper_competition_2026_11",
        label="Moomoo paper competition fees ($0.99/order) + $0.001/share slippage assumption",
        provenance=MOOMOO_PAPER_COMPETITION_SOURCE,
        platform_fee_per_order=0.99,
        sec_fee_rate=0.0,
        sec_fee_min=0.0,
        taf_per_share=0.000166,
        taf_cap=8.30,
        cat_per_share=0.0,
    ),
    # Kept so the pre-parameterisation matrix can be reproduced exactly and compared.
    "paper_v2_legacy": CostModel(
        model_id="paper_v2_legacy",
        label="Legacy assumption: $0.0035/share commission + $0.001/share slippage",
        provenance="Original research assumption, not the moomoo fee schedule",
        commission_per_share=0.0035,
        sec_fee_rate=0.0,
        sec_fee_min=0.0,
        cat_per_share=0.0,
    ),
}

DEFAULT_COST_MODEL = "moomoo_us_retail_2026_10"


def get(model_id: str | None) -> CostModel:
    try:
        return MODELS[model_id or DEFAULT_COST_MODEL]
    except KeyError as exc:
        raise ValueError(f"unknown cost model {model_id!r}; known: {sorted(MODELS)}") from exc


def with_slippage(model: CostModel, slippage_per_share: float | None) -> CostModel:
    if slippage_per_share is None:
        return model
    return replace(model, slippage_per_share=float(slippage_per_share))
