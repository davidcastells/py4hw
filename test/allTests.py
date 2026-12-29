# -*- coding: utf-8 -*-
"""
Created on Wed Jan 19 10:27:26 2022

@author: dcr
"""

from pathlib import Path

import pytest

unit_tests = Path(__file__).resolve().parent / 'unit'
pytest.main(args=['--full-trace', str(unit_tests)])