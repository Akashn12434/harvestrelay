"""Immutable inputs and outputs for a single whole-kilogram delivery run."""

from datetime import date, datetime
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Kilograms = Annotated[int, Field(strict=True, ge=0)]
PositiveKg = Annotated[int, Field(strict=True, gt=0)]
Grade = Literal["standard", "small"]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class Evidence(Model):
    source_id: Name
    sender: Name
    quote: Name
    timestamp: datetime


class LotQuantity(Model):
    lot_id: Name
    kg: PositiveKg


class Order(Model):
    order_id: Name
    buyer_id: Name
    confirmed_kg: PositiveKg
    confirmation_order: Annotated[int, Field(ge=1)]
    packed: tuple[LotQuantity, ...] = ()

    @property
    def packed_kg(self) -> int:
        return sum(item.kg for item in self.packed)

    @model_validator(mode="after")
    def check_packed(self) -> Self:
        if self.packed_kg > self.confirmed_kg:
            raise ValueError("Packed quantity exceeds confirmed demand")
        if len({item.lot_id for item in self.packed}) != len(self.packed):
            raise ValueError("Duplicate packed lot on one order")
        return self


class StockLot(Model):
    lot_id: Name
    grower_id: Name
    grade: Grade
    total_kg: Kilograms
    evidence: Evidence | None = None


class BuyerRestriction(Model):
    buyer_id: Name
    order_id: Name
    allow_substitute: bool
    max_substitute_kg: Kilograms
    evidence: Evidence | None = None

    @model_validator(mode="after")
    def check_permission(self) -> Self:
        if not self.allow_substitute and self.max_substitute_kg:
            raise ValueError("A denied substitution must have a zero limit")
        return self


class DeliveryRun(Model):
    run_id: Name
    board_id: Name
    delivery_date: date
    orders: tuple[Order, ...]
    stock_lots: tuple[StockLot, ...]
    restrictions: tuple[BuyerRestriction, ...] = ()
    pending_evidence: tuple[Evidence, ...] = ()

    @field_validator("stock_lots")
    @classmethod
    def deduplicate_offers(cls, lots: tuple[StockLot, ...]) -> tuple[StockLot, ...]:
        """One offer describes one lot. Only an identical message replay is safe to ignore."""
        by_source: dict[str, StockLot] = {}
        unique = []
        for lot in lots:
            if lot.evidence:
                source_id = lot.evidence.source_id
                if source_id in by_source:
                    if by_source[source_id] != lot:
                        raise ValueError(f"Conflicting stock offers for source {source_id}")
                    continue
                by_source[source_id] = lot
            unique.append(lot)
        return tuple(unique)

    @model_validator(mode="after")
    def check_references(self) -> Self:
        orders = {order.order_id: order for order in self.orders}
        lots = {lot.lot_id for lot in self.stock_lots}
        if len(orders) != len(self.orders) or len(lots) != len(self.stock_lots):
            raise ValueError("Order and lot IDs must be unique within a delivery run")
        if len({order.confirmation_order for order in self.orders}) != len(self.orders):
            raise ValueError("Confirmation positions must be unique")
        for order in self.orders:
            if any(item.lot_id not in lots for item in order.packed):
                raise ValueError(f"Unknown packed lot for {order.order_id}")
        if len({rule.order_id for rule in self.restrictions}) != len(self.restrictions):
            raise ValueError("Each order can have only one current buyer restriction")
        for rule in self.restrictions:
            order = orders.get(rule.order_id)
            if order is None or order.buyer_id != rule.buyer_id:
                raise ValueError(f"Restriction does not match order and buyer: {rule.order_id}")
        return self


class OrderAllocation(Model):
    order_id: Name
    lots: tuple[LotQuantity, ...]
    unmet_kg: Kilograms
    reason: Name | None = None

    @property
    def fulfilled_kg(self) -> int:
        return sum(item.kg for item in self.lots)


class UnusedStock(Model):
    lot_id: Name
    kg: PositiveKg
    reason: Name


class AllocationPlan(Model):
    run_id: Name
    status: Literal["proposed", "blocked"]
    allocations: tuple[OrderAllocation, ...] = ()
    unused_stock: tuple[UnusedStock, ...] = ()
    blockers: tuple[Name, ...] = ()

    @property
    def fulfilled_kg(self) -> int:
        return sum(row.fulfilled_kg for row in self.allocations)

    @model_validator(mode="after")
    def check_status(self) -> Self:
        if self.status == "blocked":
            if not self.blockers or self.allocations or self.unused_stock:
                raise ValueError("A blocked plan must contain reasons and no proposed quantities")
        elif self.blockers:
            raise ValueError("A proposed plan cannot have unresolved blockers")
        return self
