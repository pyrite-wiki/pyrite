"""Spike prototype B: greedy t-wise covering arrays, deterministic.

``rows(cells, t)`` returns a subset of ``cells`` (tuples of value indices, the
cells the matrix really has, so a pruned matrix stays pruned) in which every
combination of values of every ``t`` axes that some cell has appears at least once.
"""

from itertools import combinations


def rows(cells: list[tuple], t: int = 2) -> list[tuple]:
    groups = list(combinations(range(len(cells[0])), t))

    def covers(cell):
        return {(g, tuple(cell[i] for i in g)) for g in groups}

    need = set().union(*(covers(c) for c in cells))
    left = {c: covers(c) for c in cells}
    chosen = []
    while need:
        # most new combinations; ties go to the last cell in sort order
        best = max(left, key=lambda c: (len(left[c] & need), tuple(c)))
        chosen.append(best)
        need -= left.pop(best)
    return sorted(chosen)
