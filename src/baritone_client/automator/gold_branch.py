"""Choose a gold search origin without losing the tunnel used for return."""

GOLD_MIN_Y = -16
MIN_RISE = 8
RETRY_KEY = "gold_retry_branch"


class MiningRoute:
    """Only the selected prefix is open tunnel to the planner."""

    def __init__(self, skipped, spine, record, *, gold):
        self.skipped = skipped
        self.original = spine
        self.spine = spine
        if not gold:
            return
        # Prefer the last of equally deep points, avoiding unnecessary truncation.
        deepest = min(reversed(spine), key=lambda cell: cell[1])
        end = len(spine) - 1
        if spine[-1][1] - deepest[1] >= MIN_RISE:
            end = spine.index(deepest)
        retry = record.get(RETRY_KEY)
        if isinstance(retry, dict) and retry.get("end") == list(spine[-1]):
            for index in range(1, end):
                if list(spine[index]) == retry.get("start"):
                    end = index
                    break
        self.spine = spine[:end + 1]
        if end < len(spine) - 1:
            print(f"GOLD TRIP: branching at step {end} {spine[end]} instead of {spine[-1]}")

    def complete(self, trail):
        """Keep the old tail until an actual fork or verified break replaces it."""
        trail = list(trail)
        return self.skipped + (self.original if trail == self.spine else trail)

    def record_result(self, record, trail, reason, gained):
        """Called only after a verified gold return. Skip already tried backtracks."""
        from ..common.tunnel_miner import BACKTRACK_STEPS

        # After exhausting the first steps, cycle back to the deep branch.
        index = len(trail) - 1 - (BACKTRACK_STEPS + 1)
        if not gained and reason != "no safe route":
            return
        if gained or index < 1 or trail[index][1] > min(c[1] for c in record["spine"]) + MIN_RISE:
            record.pop(RETRY_KEY, None)
        else:
            start = list(trail[index])
            record[RETRY_KEY] = {"end": record["spine"][-1], "start": start}
            print(f"GOLD TRIP: no safe route and no gain; next branch at {start}")
