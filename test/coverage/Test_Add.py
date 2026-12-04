# -*- coding: utf-8 -*-
import py4hw
import py4hw.debug
import pytest
from py4hw.toggle_coverage import ToggleCoverage


class Test_Add:

    @classmethod
    def setup_class(cls):
        sys = py4hw.HWSystem()
        a = sys.wire("a", 32)
        b = sys.wire("b", 32)
        r = sys.wire("r", 32)
        py4hw.Add(sys, "add1", a, b, r)
        cls.cov = ToggleCoverage(sys)
        cls.circuit = (sys, a, b, r)
    
    
    def test_1(self):
        sys, a, b, r = self.circuit
        a.put(10)
        b.put(20)
        sys.getSimulator().clk(1)
        assert (r.get() == 30)

    
        import random
        rng = random.Random(1)                       
        for _ in range(200):
            va = rng.getrandbits(32)
            vb = rng.getrandbits(32)
            a.put(va)
            b.put(vb)
            sys.getSimulator().clk(1)
            assert(r.get() == (va + vb) & 0xFFFFFFFF)
        
    def test_Integrity(self):
        sys = py4hw.HWSystem()
        
        a = sys.wire("a", 32)
        b = sys.wire("b", 32)
        c = sys.wire("c", 32)
        r1 = sys.wire("r", 32)
        r2 = sys.wire("r2", 32)
        
        py4hw.Add(sys, "add1", a,b, r1)
        py4hw.Add(sys, "add2", r1, c, r2)
        
        py4hw.Constant(sys, "a", 10, a)
        py4hw.Constant(sys, "b", 20, b)
        py4hw.Constant(sys, "c", 5, c)
        py4hw.Scope(sys, "r2", r2)
        
        py4hw.debug.checkIntegrity(sys)
        # py4hw.debug.printHierarchy(sys)
        
        # print('RESET')
        # sim = sys.getSimulator()
        
        # print()
        # print('CLK')
        # sim.clk(1)

    def test_verilog_gen(self):
        sys = py4hw.HWSystem()
        
        a = sys.wire("a", 32)
        b = sys.wire("b", 32)
        r = sys.wire("r", 32)
        
        dut = py4hw.Add(sys, "abs", a, b, r)

        rtl = py4hw.VerilogGenerator(dut)
        print(rtl.getVerilogForHierarchy(dut))

if __name__ == '__main__':
    pytest.main(args=['-s', 'Test_Add.py'])