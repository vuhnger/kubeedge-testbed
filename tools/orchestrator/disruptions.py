from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from .plan import Cycle, PartitionCycle
from .ports import ImpairmentDriver, Outage

logger = logging.getLogger(__name__)


class WrongCycleKind(TypeError):
    pass


@dataclass(frozen=True)
class NetemDisruptor:
    netem: ImpairmentDriver
    data_interface_of: Callable[[str], str]
    now: Callable[[], datetime]

    def disrupt(self, cycle: Cycle) -> Outage:
        if not isinstance(cycle, PartitionCycle):
            raise WrongCycleKind(
                f"the netem disruptor handles '{PartitionCycle.kind}' cycles, not '{cycle.kind}'"
            )
        interface = self.data_interface_of(cycle.target_node)
        logger.info("impairing %s on %s", cycle.target_node, interface)
        began_at = self.now()
        self.netem.apply(cycle.target_node, interface, cycle.impairment, cycle.hold_seconds)
        return Outage(
            began_at=began_at,
            ended_at=began_at + timedelta(seconds=cycle.hold_seconds),
            end_was_observed=False,
        )

    def restore(self, target_node: str) -> None:
        interface = self.data_interface_of(target_node)
        logger.info("restoring %s on %s", target_node, interface)
        self.netem.clear(target_node, interface)
