"""GoF Facade: submit durable commands without executing the world in HTTP. 规范位置：app.simulation.facade。"""
from app.simulation.commands import CommandEnvelope, CommandReceipt
from app.simulation.ports import CommandInbox, ReadService


class SimulationFacade:
    def __init__(self, inbox: CommandInbox, reads: ReadService) -> None:
        self.inbox = inbox
        self.reads = reads

    async def submit(self, envelope: CommandEnvelope, *, correlation_id: str | None = None) -> CommandReceipt:
        if correlation_id is None:
            return await self.inbox.append(envelope)
        return await self.inbox.append(envelope, correlation_id=correlation_id)
