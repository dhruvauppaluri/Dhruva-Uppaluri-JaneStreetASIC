import re,sys
for f in sys.argv[1:]:
    txt=open(f).read()
    ent=re.findall(r'violation type: (\w+) congestion.*?congestion:(\d+)\s*\n\s*bbox = \(([\d.]+), ([\d.]+)\)',txt,re.S)
    tot={'Horizontal':0,'Vertical':0}; grid={}
    for d,c,x,y in ent:
        c=int(c); tot[d]+=c
        k=(int(float(y)//100),int(float(x)//100)); grid[k]=grid.get(k,0)+c
    print(f, 'gcells',len(ent),'overflow',tot)
    print('   y\\x '+''.join('%5d'%(i*100) for i in range(18)))
    for yy in range(7,-1,-1):
        print('%5d  '%(yy*100)+''.join('%5s'%(grid.get((yy,xx),'.')) for xx in range(18)))
