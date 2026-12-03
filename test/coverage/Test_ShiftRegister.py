# -*- coding: utf-8 -*-
"""
Created on Sun Aug 17 10:07:59 2025

@author: dcr
"""

import py4hw
import pytest
from py4hw.toggle_coverage import ToggleCoverage


class Test_ShiftRegister:

    @classmethod
    def setup_class(cls):
        hw = py4hw.HWSystem()

        lin = hw.wire('lin', 8)
        lout = hw.wire('lout', 8)

        rin = hw.wire('rin', 8)
        rout = hw.wire('rout', 8)

        sl = hw.wire('sl')
        sr = hw.wire('sr')

        py4hw.ShiftRegisterBidirectional(hw, 'shift', lin, rin, lout, rout, sl, sr, 3)
        cls.cov = ToggleCoverage(hw)
        cls.circuit = (hw, lin, rin, lout, rout, sl, sr)

    def test_shift_right(self):
        hw, lin, rin, lout, rout, sl, sr = self.circuit
        sim = hw.getSimulator()

        sl.put(0)
        sr.put(1)
        lin.put(0)
        for _ in range(3):
            sim.clk(1)

        q = [0, 0, 0]
        for v in [1, 2, 3, 4, 5]:
            lin.put(v)
            sim.clk(1)
            q = [v] + q[:-1]
            assert(lout.get() == q[0])
            assert(rout.get() == q[2])

        import random
        rng = random.Random(1)
        sim = hw.getSimulator()
        sl.put(0)
        sr.put(1)
        lin.put(0)
        sim.clk(3)
        q = [0, 0, 0]
        for _ in range(200):
            op = rng.choice(['right', 'left', 'hold'])
            vl = rng.getrandbits(8)
            vr = rng.getrandbits(8)
            lin.put(vl)
            rin.put(vr)
            sl.put(int(op == 'left'))
            sr.put(int(op == 'right'))
            sim.clk(1)
            if op == 'right':
                q = [vl] + q[:-1]
            elif op == 'left':
                q = q[1:] + [vr]
            assert(lout.get() == q[0])
            assert(rout.get() == q[2])

    def test_shift_left(self):
        hw, lin, rin, lout, rout, sl, sr = self.circuit
        sim = hw.getSimulator()

        sl.put(1)
        sr.put(0)
        rin.put(0)
        for _ in range(3):
            sim.clk(1)

        q = [0, 0, 0]
        for v in [1, 2, 3, 4, 5]:
            rin.put(v)
            sim.clk(1)
            q = q[1:] + [v]
            assert(lout.get() == q[0])
            assert(rout.get() == q[2])

    def test_hold(self):
        hw, lin, rin, lout, rout, sl, sr = self.circuit
        sim = hw.getSimulator()

        sl.put(0)
        sr.put(1)
        for v in [1, 2, 3]:
            lin.put(v)
            sim.clk(1)

        sr.put(0)
        lin.put(9)
        sim.clk(2)
        assert(lout.get() == 3)
        assert(rout.get() == 1)

if __name__ == '__main__':
    pytest.main(args=['-s', 'Test_ShiftRegister.py'])
