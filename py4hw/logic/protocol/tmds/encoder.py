import py4hw

class tmds_encoder(py4hw.Logic):
    def __init__(self, parent, name, data, c0, c1, blank, encoded):
        super().__init__(parent, name)
        
        assert(data.getWidth() == 8)
        
        self.addIn('data', data)
        self.addIn('c0', c0)
        self.addIn('c1', c1)
        self.addIn('blank', blank)
        
        assert(encoded.getWidth() == 10)
        self.addOut('q_encoded', encoded)
        
    def clock(self):
        # to force 
        pass
        
    def verilogBody(self):

        s = ''
        
        clk_name = py4hw.getObjectClockDriver(self).name
        
        s = '''
    wire [3:0] num_ones = data[0] + data[1] + data[2] + data[3] + data[4] + data[5] + data[6] + data[7];
    wire use_xnor = (num_ones > 4) || ((num_ones == 4) && (data[0] == 0));

    wire [8:0] q_m;
    reg [9:0] encoded;
    
    assign q_encoded = encoded;
    
    assign q_m[0] = data[0];
    assign q_m[1] = q_m[0] ^ (use_xnor ? ~data[1] : data[1]);
    assign q_m[2] = q_m[1] ^ (use_xnor ? ~data[2] : data[2]);
    assign q_m[3] = q_m[2] ^ (use_xnor ? ~data[3] : data[3]);
    assign q_m[4] = q_m[3] ^ (use_xnor ? ~data[4] : data[4]);
    assign q_m[5] = q_m[4] ^ (use_xnor ? ~data[5] : data[5]);
    assign q_m[6] = q_m[5] ^ (use_xnor ? ~data[6] : data[6]);
    assign q_m[7] = q_m[6] ^ (use_xnor ? ~data[7] : data[7]);
    assign q_m[8] = ~use_xnor;
    
    
    reg signed [4:0] cnt = 0;
    wire [3:0] q_m_ones = q_m[0] + q_m[1] + q_m[2] + q_m[3] + q_m[4] + q_m[5] + q_m[6] + q_m[7];
    '''
        s += f'    always @(posedge {clk_name}) begin\n'
        s += '''

        if (blank) begin
            cnt <= 0;
            case ({c1, c0})
                2'b00:   encoded <= 10'b1101010100;
                2'b01:   encoded <= 10'b0010101011;
                2'b10:   encoded <= 10'b0101010100;
                default: encoded <= 10'b1010101011;
            endcase
        end else begin
            if (cnt == 0 || q_m_ones == 4) begin
                encoded[9]   <= ~q_m[8];
                encoded[8]   <= q_m[8];
                encoded[7:0] <= q_m[8] ? q_m[7:0] : ~q_m[7:0];
                if (q_m[8] == 0)
                    cnt <= cnt + (8 - (q_m_ones << 1));
                else
                    cnt <= cnt + ((q_m_ones << 1) - 8);
            end else if ((cnt > 0 && q_m_ones > 4) || (cnt < 0 && q_m_ones < 4)) begin
                encoded[9]   <= 1'b1;
                encoded[8]   <= q_m[8];
                encoded[7:0] <= ~q_m[7:0];
                cnt <= cnt + (q_m[8] << 1) + (8 - (q_m_ones << 1));
            end else begin
                encoded[9]   <= 1'b0;
                encoded[8]   <= q_m[8];
                encoded[7:0] <= q_m[7:0];
                cnt <= cnt - (~q_m[8] << 1) + ((q_m_ones << 1) - 8);
            end
        end
    end

'''
        return s
