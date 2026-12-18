from itertools import cycle

from guardian.collectors import Neighbor, Probe


class Fixtures:
    def __init__(self, outage: bool = False) -> None:
        self.timeouts_remaining = 4 if outage else 0
        self.samples = cycle([1, 4, 3, 8, 5, 7, 2, 6])
        self.round = 0

    async def collect(self, job: str) -> list[Neighbor | Probe]:
        if job == "inventory":
            self.round += 1
            names = ["Studio laptop", "Kitchen speaker", "Hallway access point", "Media console"]
            if self.round % 3 == 2:
                names.append("Guest tablet")
            return [Neighbor(name, "demo0", f"192.0.2.{i}", f"02:00:00:00:00:{i}", "fixture")
                    for i, name in enumerate(names, 10)]
        n = next(self.samples)
        if job == "gateway":
            if self.timeouts_remaining:
                self.timeouts_remaining -= 1
                return [Probe("gateway", "192.0.2.1", "demo0", None, "error", None, "timeout")]
            return [Probe("gateway", "192.0.2.1", "demo0", None, "ok", n / 2)]
        return [Probe(kind, host, "demo0", "198.51.100.1", "ok", base + n * scale)
                for host, kind, base, scale in [
                    ("north.example", "dns", 5, 1), ("north.example", "https", 32, 3),
                    ("south.example", "dns", 8, 2), ("south.example", "https", 45, 2)]]
