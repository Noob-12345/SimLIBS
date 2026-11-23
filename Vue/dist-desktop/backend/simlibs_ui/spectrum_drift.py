"""Linedatabase-backed drift correction migrated from ElementsDetectionApplication."""
from dataclasses import dataclass
from pathlib import Path
import re
import numpy as np
from scipy.optimize import linear_sum_assignment

SOURCE_SHA256='fcf7fced63e4bbd6a82322f8a2796fa53973d82999ea876fa794663a5ad6f9'
K_B=8.617330350e-5; TEMPERATURE=10000.0; MAX_MATCH_PAIRS=2_000_000
ION_ORDER={'I':1,'II':2,'III':3,'IV':4,'V':5,'VI':6,'VII':7,'VIII':8,'IX':9,'X':10}
ION_RE=re.compile(r'^(?P<element>.*?)(?P<ion>I{1,3}|IV|V|VI|VII|VIII|IX|X)$')

@dataclass
class LineFamily:
    name:str; element:str; species:str; wavelength:np.ndarray; relative_intensity:np.ndarray; A:np.ndarray; energy:np.ndarray; g:np.ndarray; source:str
    @property
    def count(self): return int(self.wavelength.size)

@dataclass
class DriftCorrectionModel:
    degree:int; coefficients:np.ndarray; exp_wl:np.ndarray; theo_wl:np.ndarray; calibration_element:str=''; calibration_source:str=''; family_names:tuple[str,...]=()
    @property
    def n_line(self): return int(self.exp_wl.size)
    def correct(self,wavelength): return np.polyval(self.coefficients,np.asarray(wavelength,dtype=float))
    def drift(self,wavelength): return self.correct(wavelength)-np.asarray(wavelength,dtype=float)

def _as_float(value):
    try:
        out=float(value)
        return out if np.isfinite(out) else None
    except (TypeError,ValueError): return None

def _parse_family(path,T=TEMPERATURE):
    rows=[]
    try: lines=path.read_text(encoding='utf-8-sig').splitlines()
    except UnicodeDecodeError: lines=path.read_text(encoding='gb18030').splitlines()
    for line in lines[2:]:
        cells=line.split(',')
        if len(cells)<8: continue
        wl,A,energy,g=(_as_float(cells[i]) for i in (1,2,3,7))
        if wl is None or A is None or energy is None or g is None or wl<=0 or A<=0 or g<=0: continue
        rows.append((wl*.1,A,energy*1.2398e-4,g))
    if not rows:return None
    arr=np.asarray(rows,float);wl,A,E,g=arr.T;U=g*np.exp(-E/(K_B*T));total=float(U.sum())
    if not np.isfinite(total) or total<=0:return None
    match=ION_RE.match(path.stem);element=match.group('element') if match else path.stem;species=match.group('ion') if match else ''
    return LineFamily(path.stem,element,species,wl,(A*U)/(total*wl),A,E,g,str(path))

def load_line_families(database_dir,T=TEMPERATURE):
    root=Path(database_dir).resolve()
    if not root.is_dir():raise FileNotFoundError('元素谱线库目录不存在：'+str(root))
    families=[]
    for path in sorted(root.glob('*.csv')):
        family=_parse_family(path,T)
        if family:families.append(family)
    if not families:raise FileNotFoundError('元素谱线库没有可用 CSV：'+str(root))
    return families

def split_element_name(name):
    match=ION_RE.match(str(name).strip())
    return (match.group('element'),match.group('ion')) if match else (str(name).strip(),'')

def _family_key(family): return (family.element,ION_ORDER.get(family.species,999),family.species)

def _match_family(family,exp_wl,exp_int,tolerance,alpha=1.0,beta=1.0):
    exp=np.asarray(exp_wl,float);intensity=np.asarray(exp_int,float);theo=family.wavelength
    if exp.ndim!=1 or intensity.ndim!=1 or exp.size!=intensity.size or not np.isfinite(exp).all() or not np.isfinite(intensity).all():raise ValueError('实验峰位/强度必须是一维有限数组')
    if exp.size*theo.size>MAX_MATCH_PAIRS:raise ValueError('峰位与线库组合数超限，未静默抽样')
    if not np.isfinite(tolerance) or tolerance<=0:raise ValueError('匹配容差须为正有限数')
    big=1e6;rows=max(exp.size,theo.size);cost=np.full((rows,rows),big,float)
    distance=np.abs(theo[:,None]-exp[None,:]);valid=distance<=tolerance
    cost[:theo.size,:exp.size][valid]=alpha*distance[valid]-beta*intensity[None,:].repeat(theo.size,axis=0)[valid]
    ri,ci=linear_sum_assignment(cost);pairs=[]
    for i,j in zip(ri,ci):
        if i<theo.size and j<exp.size and cost[i,j]<big:pairs.append((float(exp[j]),float(theo[i]),float(intensity[j]),int(i)))
    pairs.sort();return pairs

def _match_group(group,exp_wl,exp_int,tolerance,alpha=1.0,beta=1.0):
    """Match all ion stages as one weighted bipartite graph."""
    exp=np.asarray(exp_wl,float);intensity=np.asarray(exp_int,float)
    entries=[(family,index) for family in sorted(group,key=_family_key) for index in range(family.count)]
    if not entries:return []
    theo=np.asarray([family.wavelength[index] for family,index in entries],float)
    if exp.size*theo.size>MAX_MATCH_PAIRS:raise ValueError('峰位与元素族线库组合数超限，未静默抽样')
    distance=np.abs(theo[:,None]-exp[None,:]);valid=distance<=tolerance;size=max(theo.size,exp.size);cost=np.full((size,size),1e6,float)
    cost[:theo.size,:exp.size][valid]=distance[valid]-intensity[None,:].repeat(theo.size,axis=0)[valid]
    ri,ci=linear_sum_assignment(cost);pairs=[]
    for i,j in zip(ri,ci):
        if i<theo.size and j<exp.size and cost[i,j]<1e6:pairs.append((float(exp[j]),float(theo[i]),float(intensity[j]),entries[i]))
    pairs.sort();return pairs

def match_element_families(families,exp_wl,exp_int,element,tolerance,alpha=1.0,beta=1.0):
    selected=[f for f in families if f.element.lower()==str(element).strip().lower()]
    def collect(group):
        raw=_match_group(group,exp_wl,exp_int,tolerance,alpha,beta)
        pairs=[((p[0],p[1],p[2],p[3][1]),p[3][0]) for p in raw]
        unique={pair[0][0]:pair for pair in pairs}
        return sorted(unique.values(),key=lambda item:item[0])
    preferred=collect(selected) if selected else []
    source='preferred' if len({p[0] for p,_ in preferred})>=2 else 'fallback'
    chosen=selected; pairs=preferred
    if source=='fallback':
        candidates=[]
        for element_name in sorted({f.element for f in families}):
            group=[f for f in families if f.element==element_name];candidate=collect(group)
            if len({p[0] for p,_ in candidate})>=2:candidates.append((len(candidate),element_name,group,candidate))
        if not candidates:raise ValueError('校正元素及候选元素族均不足2条有效匹配')
        _,_,chosen,pairs=max(candidates,key=lambda item:(item[0],item[1]))
    if len({p[0] for p,_ in pairs})<2:raise ValueError('有效匹配实验波长少于2个，无法拟合漂移校正')
    return chosen,pairs,source

def fit_drift_correction(exp_wl,theo_wl,max_degree=3,calibration_element='',calibration_source='',family_names=()):
    exp=np.asarray(exp_wl,float);theo=np.asarray(theo_wl,float)
    if exp.ndim!=1 or theo.ndim!=1 or exp.size!=theo.size: raise ValueError('实验峰位与理论位置数量不一致')
    valid=np.isfinite(exp)&np.isfinite(theo);exp=exp[valid];theo=theo[valid]
    if exp.size<2 or np.unique(exp).size<2:raise ValueError('匹配谱线/唯一实验峰位少于2条，无法拟合漂移校正')
    order=np.argsort(exp);exp=exp[order];theo=theo[order];degree=min(exp.size-1,int(max_degree),np.unique(exp).size-1);coef=np.polyfit(exp,theo,degree)
    return DriftCorrectionModel(degree,coef,exp,theo,calibration_element,calibration_source,tuple(f.name for f in family_names))

def match_peaks_to_reference(exp_wl,reference_wl,tolerance):
    """Compatibility helper using the same Hungarian assignment semantics."""
    exp=np.asarray(exp_wl,float);ref=np.asarray(reference_wl,float)
    if not np.isfinite(exp).all() or not np.isfinite(ref).all():raise ValueError('峰位或参考位置存在非有限数值')
    if exp.size*ref.size>MAX_MATCH_PAIRS:raise ValueError('峰位与参考位置组合数超限')
    if not np.isfinite(tolerance) or tolerance<=0:raise ValueError('匹配容差须为正的有限数值')
    cost=np.full((max(exp.size,ref.size),max(exp.size,ref.size)),1e6,float);dist=np.abs(ref[:,None]-exp[None,:]);valid=dist<=tolerance;cost[:ref.size,:exp.size][valid]=dist[valid]
    ri,ci=linear_sum_assignment(cost);pairs=[(float(exp[j]),float(ref[i])) for i,j in zip(ri,ci) if i<ref.size and j<exp.size and cost[i,j]<1e6];pairs.sort()
    return np.asarray([p[0] for p in pairs]),np.asarray([p[1] for p in pairs])
