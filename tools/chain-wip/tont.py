import sys; sys.path.insert(0,"/home/user/trading-bot-nas/pay-server/releases/pay-20261224-1600")
import nas_pay_server as m, binascii, json
m.binascii=binascii
exec(compile(open("/tmp/w/tonblock.py").read(),"tb","exec"),m.__dict__)
