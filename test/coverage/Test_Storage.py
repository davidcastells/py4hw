# -*- coding: utf-8 -*-
"""
Created on Wed Dec  6 21:27:55 2023

@author: dcastel1
"""

import py4hw
import py4hw.debug
import pytest
from py4hw.toggle_coverage import ToggleCoverage


class Test_Sign:

    @classmethod
    def setup_class(cls):
        sys = py4hw.HWSystem()

        a_reg = sys.wire('a_reg', 8)
        r_reg = sys.wire('r_reg', 8)
        a_treg = sys.wire('a_treg', 8)
        r_treg = sys.wire('r_treg', 8)

        a_ereg = sys.wire('a_ereg', 8)
        r_ereg = sys.wire('r_ereg', 8)
        e = sys.wire('e')
        rst = sys.wire('rst')

        py4hw.Reg(sys, 'reg', a_reg, r_reg)
        py4hw.TReg(sys, 'treg', a_treg, r_treg)
        py4hw.Reg(sys, 'ereg', a_ereg, r_ereg, enable=e, reset=rst)
        cls.cov = ToggleCoverage(sys)
        cls.circuit = (sys, a_reg, r_reg, a_treg, r_treg)
        cls.ereg = (a_ereg, e, rst, r_ereg)

    def test_reg(self):
        sys, a_reg, r_reg, a_treg, r_treg = self.circuit
        sim = sys.getSimulator()

        for v in [0x00, 0xFF, 0xAA, 0x55, 0x00]:
            a_reg.put(v)
            sim.clk(1)
            assert(r_reg.get() == v)


    def test_treg(self):
        sys, a_reg, r_reg, a_treg, r_treg = self.circuit
        sim = sys.getSimulator()

        exp = 0
        for t in [0, 1, 0, 1, 1, 0, 1]:
            a_treg.put(t)
            sim.clk(1)
            exp = exp ^ t
            assert(r_treg.get() == exp)

    def test_reg_enable_reset(self):
        sys = self.circuit[0]
        a_ereg, e, rst, r_ereg = self.ereg
        sim = sys.getSimulator()

        e.put(1)
        rst.put(0)
        a_ereg.put(0x5A)
        sim.clk(1)
        assert(r_ereg.get() == 0x5A)

        e.put(0)
        a_ereg.put(0xFF)
        sim.clk(1)
        assert(r_ereg.get() == 0x5A)

        rst.put(1)
        sim.clk(1)
        assert(r_ereg.get() == 0)
        rst.put(0)


if __name__ == '__main__':
    pytest.main(args=['-s', 'Test_Storage.py'])
