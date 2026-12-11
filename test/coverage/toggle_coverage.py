import math

from py4hw.base import Logic
from py4hw.logic.bitwise import Constant


def all_wires(circuit):
    wires = list(circuit._wires.values())
    for child in circuit.children.values():
        wires += all_wires(child)
    return wires


def is_clock(w):
    return w.name == 'clk'


def is_constant(w):
    source = w.getSource()
    return source is not None and isinstance(source.parent, Constant)


def wires_to_measure(circuit):
    wires = []
    for w in all_wires(circuit):
        if is_clock(w) or is_constant(w):
            continue
        wires.append(w)
    return wires


def asciiProgressBar(n, t):
    p = n * 100 / t
    pl = 45
    pok = math.ceil(pl * n / t)
    pko = pl - pok

    sok = '█' * pok
    sko = '░' * pko
    sp = '{:.1f} %'.format(p)
    return '{:8} |{}{}|'.format(sp, sok, sko)


class ToggleCoverage(Logic):
    def __init__(self, parent, name='toggle_cov'):
        wires = wires_to_measure(parent)
        super().__init__(parent, name)
        self.wires = wires
        self.last = {w: w.get() for w in wires}
        self.rise = {w: 0 for w in wires}
        self.fall = {w: 0 for w in wires}

    def propagate(self):
        for w in self.wires:
            now = w.get()
            before = self.last.get(w, now)
            changed = before ^ now
            self.rise[w] |= changed & now
            self.fall[w] |= changed & before
            self.last[w] = now

    def covered_bits(self, w):
        return (self.rise[w] & self.fall[w]).bit_count()

    def covered_and_total(self):
        covered = sum(self.covered_bits(w) for w in self.wires)
        total = sum(w.getWidth() for w in self.wires)
        return covered, total

    def percent(self):
        covered, total = self.covered_and_total()
        return 100 * covered / total

    def report(self):
        covered, total = self.covered_and_total()
        if total == 0:
            return 'Toggle coverage: sin bits que medir'
        lines = ['Toggle coverage ' + asciiProgressBar(covered, total)]
        for w in self.wires:
            missing = [i for i in range(w.getWidth())
                       if not (self.rise[w] & self.fall[w]) >> i & 1]
            if missing:
                lines.append('  {} bits sin cubrir: {}'.format(w.getFullPath(), missing))
        return '\n'.join(lines)
