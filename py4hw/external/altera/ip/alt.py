# -*- coding: utf-8 -*-
"""
Created on Mon Oct  5 23:06:07 2026

@author: dcr
"""


import py4hw
import re
from intelhex import IntelHex


class alt_jtag_atlantic (py4hw.Logic):
    
    def __init__(self, parent, name, reset, tx_data, tx_ready, tx_valid):
        
        super().__init__(parent, name)
        
        assert(tx_data.getWidth() == 8)
        
        self.reset = self.addIn('reset', reset)
        self.tx_data = self.addIn('tx_data', tx_data)
        self.tx_ready = self.addOut('tx_ready', tx_ready)
        self.tx_valid = self.addIn('tx_valid', tx_valid)

        
    def structureName(self):
        return 'alt_jtag_atlantic_wrapper'
    
    def clock(self):
        pass
    
    def verilogBody(self):
        
        clk_name = py4hw.getObjectClockDriver(self).name

        ret = ''
        
        ret += 'reg [7:0]   r_dat;\n'
        ret += 'wire        r_ena;\n'
        ret += 'reg    r_tx_ready;\n'

        ret += 'assign tx_ready = r_tx_ready;\n'

        ret += 'always @(posedge atlantic_clk) begin\n'
        ret += 'if (tx_valid & r_ena) begin\n'
        ret += " r_tx_ready <= 1'b1;\n"
        ret += ' r_dat  <= tx_data;\n'
        ret += ' end else begin\n'
        ret += " r_tx_ready <= 1'b0;\n"
        ret += 'end \n'
        ret += 'end\n'


        ret += 'alt_jtag_atlantic #('
        ret += '.INSTANCE_ID(0),'
        ret += '.LOG2_RXFIFO_DEPTH(6),'
        ret += '.LOG2_TXFIFO_DEPTH(6),'
        ret += '.SLD_AUTO_INSTANCE_INDEX("YES")'
        ret += ')\n i_uart ('
        ret += f'.clk({clk_name}),'
        ret += '.rst_n   (~reset),'
        ret += '.r_dat  (r_dat),'
        ret += '.r_ena  (r_ena),'
        ret += '.r_val  (tx_ready),\n'
        ret += '// Not interested in RX\n' 
        ret += '.t_dat  (),'
        ret += ".t_dav  (1'b1),"
        ret += '.t_ena  (),'
        ret += '.t_pause()'
        ret += ');'

        return ret




def _parse_int(s, radix):
    s = s.strip()
    return int(s, {'HEX': 16, 'BIN': 2, 'DEC': 10, 'UNS': 10, 'OCT': 8}[radix])


def load_mif(path, depth, width):
    """Parse a Quartus .mif file into a list of `depth` ints."""
    mem = [0] * depth
    addr_radix, data_radix = 'HEX', 'HEX'
    in_content = False
    text = open(path).read()
    text = re.sub(r'--.*', '', text)            # line comments
    text = re.sub(r'%.*?%', '', text, flags=re.S)  # block comments
    for stmt in text.split(';'):
        stmt = stmt.strip()
        if not stmt:
            continue
        up = stmt.upper()
        m = re.match(r'ADDRESS_RADIX\s*=\s*(\w+)', up)
        if m:
            addr_radix = m.group(1)
            continue
        m = re.match(r'DATA_RADIX\s*=\s*(\w+)', up)
        if m:
            data_radix = m.group(1)
            continue
        if up.startswith('CONTENT'):
            in_content = True
            continue
        if up == 'END':
            break
        if not in_content or ':' not in stmt:
            continue
        lhs, rhs = [x.strip() for x in stmt.split(':', 1)]
        vals = [_parse_int(v, data_radix) for v in rhs.split()]
        if lhs.startswith('['):
            lo, hi = lhs.strip('[]').split('..')
            lo, hi = _parse_int(lo, addr_radix), _parse_int(hi, addr_radix)
            for a in range(lo, hi + 1):
                mem[a] = vals[0] & ((1 << width) - 1)
        else:
            a = _parse_int(lhs, addr_radix)
            for i, v in enumerate(vals):
                mem[a + i] = v & ((1 << width) - 1)
    return mem


def load_hex(path, depth, width):
    """
    Parse an Intel HEX file (byte addressed) into a list of `depth` words.
    @todo we should substitute this by using intelhex
    
    """
    mem = [0] * depth
    bpw = (width + 7) // 8                      # bytes per word
    base = 0
    for line in open(path):
        line = line.strip()
        if not line.startswith(':'):
            continue
        n = int(line[1:3], 16)
        off = int(line[3:7], 16)
        typ = int(line[7:9], 16)
        data = bytes.fromhex(line[9:9 + 2 * n])
        if typ == 0:
            for i, byte in enumerate(data):
                baddr = base + off + i
                w, k = divmod(baddr, bpw)       # little-endian words
                if w < depth:
                    mem[w] |= byte << (8 * k)
        elif typ == 4:
            base = int.from_bytes(data, 'big') << 16
        elif typ == 1:
            break
    return [v & ((1 << width) - 1) for v in mem]


def hex_to_mif(hex_path, mif_path, word_width=8, depth=None):
    ih = IntelHex(hex_path)
    bytes_per_word = word_width // 8
    
    # Determine memory range
    min_addr = ih.minaddr()
    max_addr = ih.maxaddr()
    total_bytes = max_addr - min_addr + 1
    
    if depth is None:
        depth = (total_bytes + bytes_per_word - 1) // bytes_per_word

    with open(mif_path, 'w') as mif:
        mif.write(f"WIDTH={word_width};\n")
        mif.write(f"DEPTH={depth};\n\n")
        mif.write("ADDRESS_RADIX=HEX;\n")
        mif.write("DATA_RADIX=HEX;\n\n")
        mif.write("CONTENT BEGIN\n")

        for word_addr in range(depth):
            byte_addr = min_addr + (word_addr * bytes_per_word)
            
            # Combine bytes into a word (little-endian)
            word_val = 0
            for b in range(bytes_per_word):
                byte_val = ih[byte_addr + b] # Defaults to 0xFF if unallocated
                word_val |= (byte_val << (8 * b))
            
            # Format hex output to match exact width
            hex_digits = word_width // 4
            mif.write(f"\t{byte_addr:X} : {word_val:0{hex_digits}X};\n")

        mif.write("END;\n")





class alt_sync_ram(py4hw.Logic):
    """
    Wrapper for Quartus altsyncram.

    Single port  (raddr=None):  address / data / we / q
    Simple dual  (raddr given): write on address/data/we, read on raddr -> q

    init_file: path to a .mif or .hex file (None = no initialization).
               The same file is used by the simulator model and is emitted
               as the INIT_FILE parameter in the generated Verilog.
    The read is synchronous (one cycle latency, unregistered output).
    """

    def __init__(self, parent, name, address, data, we, q,
                 raddr=None, init_file=None, depth=None
                 #,                 device_family='Cyclone V'
                 ):

        super().__init__(parent, name)

        assert we.getWidth() == 1
        assert data.getWidth() == q.getWidth()
        if raddr is not None:
            assert raddr.getWidth() == address.getWidth()

        self.address = self.addIn('address', address)
        self.data = self.addIn('data', data)
        self.we = self.addIn('we', we)
        self.raddr = self.addIn('raddr', raddr) if raddr is not None else None
        self.q = self.addOut('q', q)

        self.width = data.getWidth()
        self.addr_width = address.getWidth()
        self.depth = depth if depth is not None else (1 << self.addr_width)
        assert self.depth <= (1 << self.addr_width)

        self.init_file = init_file
        #self.device_family = device_family
        self.dual = raddr is not None

        # simulation model
        self.mem = [0] * self.depth
        
        if init_file is not None:
            low = init_file.lower()
            if low.endswith('.mif'):
                self.mem = load_mif(init_file, self.depth, self.width)
            elif low.endswith('.hex') or low.endswith('.ihx') :
                self.mem = load_hex(init_file, self.depth, self.width)
            else:
                raise ValueError('init_file must be .mif, .hex, or .ihx')

    def getExtraFiles(self):
        import os
        dst_file = os.path.splitext(self.init_file)[0] + '.mif'
        dst_payload = self.mem_to_mif(self.width)
        
        #print('get extra files', dst_file, len(dst_payload))
        
        return [(dst_file, dst_payload)]

    def mem_to_mif(self, word_width=8, depth=None):
        bytes_per_word = word_width // 8
        
        # Determine memory range
        min_addr = 0
        max_addr = (1 << self.addr_width) - 1
        total_bytes = max_addr - min_addr + 1
        
        if depth is None:
            depth = (total_bytes + bytes_per_word - 1) // bytes_per_word

        mif = ''
        mif += f"WIDTH={word_width};\n"
        mif += f"DEPTH={depth};\n\n"
        mif += "ADDRESS_RADIX=HEX;\n"
        mif += "DATA_RADIX=HEX;\n\n"
        mif += "CONTENT BEGIN\n"

        for word_addr in range(depth):
            
            # Combine bytes into a word (little-endian)
            word_val = self.mem[word_addr]
            
            # Format hex output to match exact width
            ahex_digits = self.addr_width // 4
            hex_digits = word_width // 4
            mif += f"\t{word_addr:0{ahex_digits}X} : {word_val:0{hex_digits}X};\n"

        mif += "END;\n"
            
        return mif
        
    # def structureName(self):
    #     # one Verilog module per distinct configuration
    #     tag = 'dp' if self.dual else 'sp'
    #     h = abs(hash(self.init_file)) % 100000 if self.init_file else 0
    #     return f'alt_sync_ram_{tag}_{self.width}x{self.depth}_{h}'

    def clock(self):
        mask = (1 << self.width) - 1
        a = self.address.get()
        ra = self.raddr.get() if self.dual else a
        # read-during-write returns the new data (matches NEW_DATA mode)
        if self.we.get() and a < self.depth:
            self.mem[a] = self.data.get() & mask
            if ra == a:
                self.q.prepare(self.mem[a])
                return
        self.q.prepare(self.mem[ra] if ra < self.depth else 0)

    def verilogBody(self):
        import os
        clkname = self.getTop().clockDriver.name
        dst_file = os.path.splitext(self.init_file)[0] + '.mif'
    
        ret = ''
        ret += 'altsyncram #(\n'
        if self.dual:
            ret += '  .operation_mode("DUAL_PORT"),\n'
            ret += f'  .width_b({self.width}),\n'
            ret += f'  .widthad_b({self.addr_width}),\n'
            ret += f'  .numwords_b({self.depth}),\n'
            ret += '  .outdata_reg_b("UNREGISTERED"),\n'
            ret += '  .address_reg_b("CLOCK0"),\n'
            ret += '  .rdcontrol_reg_b("CLOCK0"),\n'
            ret += '  .read_during_write_mode_mixed_ports("DONT_CARE"),\n'
        else:
            ret += '  .operation_mode("SINGLE_PORT"),\n'
            ret += '  .outdata_reg_a("UNREGISTERED"),\n'
            ret += '  .read_during_write_mode_port_a("NEW_DATA_NO_NBE_READ"),\n'
        ret += f'  .width_a({self.width}),\n'
        ret += f'  .widthad_a({self.addr_width}),\n'
        ret += f'  .numwords_a({self.depth}),\n'
        ret += '  .width_byteena_a(1),\n'
        if self.init_file is not None:
            path = dst_file.replace('\\', '/')
            ret += f'  .init_file("{path}"),\n'
        #ret += f'  .intended_device_family("{self.device_family}"),\n'
        ret += '  .lpm_type("altsyncram")\n'
        ret += ') i0 (\n'
        ret += f'  .clock0({clkname}),\n'
        ret += '  .address_a(address),\n'
        ret += '  .data_a(data),\n'
        ret += '  .wren_a(we),\n'
        if self.dual:
            ret += '  .address_b(raddr),\n'
            ret += '  .q_b(q)\n'
        else:
            ret += '  .q_a(q)\n'
        ret += ');\n'
        return ret
