import numpy as np
import pandas as pd
import pytest
from league_data_models_v1_7 import columns,specs,split_development,metrics,fit_model,predict,LABEL_COLS

CUT={'train_cutoff_ms':100,'test_cutoff_ms':200}
def labels():
    rows=[]
    for i,(start,end) in enumerate([(10,20),(30,40),(90,101),(101,102),(110,111),(120,121),(130,180),(140,141),(150,151),(160,161),(170,171),(180,181),(199,201)]):
        period='train' if start<100 else 'validation'
        rows.append([i,start,end,period,i%2==0,period=='train' and end<100,period=='validation' and end<200])
    return pd.DataFrame(rows,columns=LABEL_COLS)

def test_allowlist_and_controls():
    c,w,f=columns(20); assert len(set(columns(20)[2]+columns(50)[2]))==143
    assert set(c)<=set(f) and set(w)<=set(f)
    assert all(x.endswith('_n') or x.startswith('diff_known_') or x in ('diff_prior_observed_games','diff_w20_games') for x in c)
    assert len(specs())==12

def test_split_and_purge():
    x=labels(); tr,sel,cal,c,p=split_development(x,CUT)
    assert c==160 and p==1
    assert tr.sum()==2 and sel.sum()==5 and cal.sum()==3
    assert x.loc[sel,'end_ms'].max()<c and x.loc[cal,'start_ms'].min()>=c
    assert not (tr&sel|tr&cal|sel&cal).any()

def test_reject_test():
    x=labels(); x.loc[0,'period']='test'
    with pytest.raises(ValueError): split_development(x,CUT)

def test_reject_wrong_flags():
    x=labels(); x.loc[2,'train_fit_eligible']=True
    with pytest.raises(ValueError): split_development(x,CUT)

def test_reject_duplicate_match():
    x=labels(); x.loc[1,'match_key']=x.loc[0,'match_key']
    with pytest.raises(ValueError): split_development(x,CUT)

def test_calibration_labels_no_selection_effect():
    x=labels(); a=split_development(x,CUT); x.loc[a[2],'blue_win']=~x.loc[a[2],'blue_win']; b=split_development(x,CUT)
    for i in range(3): assert a[i].equals(b[i])

def test_neutral_and_invalid_probability():
    m=metrics([0,1,0,1],[.5]*4); assert m['accuracy_ties_half']==.5 and m['brier']==.25 and m['roc_auc']==.5
    assert np.isclose(m['log_loss'],np.log(2))
    with pytest.raises(ValueError): metrics([0,1],[.5,np.nan])

@pytest.mark.parametrize('kind',['logistic','histgb'])
def test_model_fit_missingness(kind):
    rng=np.random.default_rng(42); n=600; a=rng.normal(size=n); y=(a+rng.normal(size=n)*.1>0).astype(int)
    X=pd.DataFrame({'a':a,'b':np.where(np.arange(n)%4==0,np.nan,a),'empty':np.nan}); model,ok,_=fit_model(kind,X.iloc[:500],y[:500],1)
    p=predict(model,X.iloc[500:],1); assert ok and np.isfinite(p).all() and len(p)==100
    assert metrics(y[500:],p)['roc_auc']>.9


def test_histgb_training_schema_and_native_missingness(tmp_path):
    import joblib
    rng=np.random.default_rng(42); n=600
    a=rng.normal(size=n); y=(a>0).astype(int)
    X=pd.DataFrame({'a':a,'partial':np.where(np.arange(n)%4==0,np.nan,a),
                    'empty':np.nan,'constant':7.,'singleton':np.where(np.arange(n)%2==0,np.nan,5.)})
    train=X.iloc[:500].copy(); future=X.iloc[500:].copy()
    # Future observations must not alter the training-only feature schema.
    future['empty']=rng.normal(size=len(future)); future['constant']=rng.normal(size=len(future))
    model,ok,_=fit_model('histgb',train,y[:500],1)
    prep=model.named_steps['columntransformer']; assert ok
    transformed=prep.transform(train)
    assert transformed.shape==(500,3)
    assert np.array_equal(transformed[:,0],train.a.to_numpy())
    assert np.array_equal(transformed[:,1],train.partial.to_numpy(),equal_nan=True)
    assert np.array_equal(transformed[:,2],train.singleton.isna().to_numpy())
    pred=predict(model,future,1)
    changed=future.copy(); changed['empty']=-999.; changed['constant']=-999.
    np.testing.assert_array_equal(pred,predict(model,changed,1))
    path=tmp_path/'model.joblib'; joblib.dump(model,path)
    np.testing.assert_array_equal(pred,predict(joblib.load(path),future,1))


def test_histgb_compatible_with_strict_binning(monkeypatch):
    from sklearn.ensemble._hist_gradient_boosting import binning
    original=binning._find_binning_thresholds
    def strict(col_data,*args,**kwargs):
        # Recreate the reported sliding_window_view precondition.
        distinct=np.unique(col_data[~np.isnan(col_data)])
        assert len(distinct)>=2
        return original(col_data,*args,**kwargs)
    monkeypatch.setattr(binning,'_find_binning_thresholds',strict)
    a=np.arange(600,dtype=float); y=(a>300).astype(int)
    X=pd.DataFrame({'a':a,'empty':np.nan,'constant':3.,'singleton':np.where(a%2==0,np.nan,2.)})
    model,ok,_=fit_model('histgb',X,y,1)
    assert ok and np.isfinite(predict(model,X,1)).all()


def test_histgb_no_informative_features():
    X=pd.DataFrame({'empty':[np.nan]*4,'constant':[1.]*4})
    with pytest.raises(ValueError,match='No informative HistGB features'):
        fit_model('histgb',X,[0,1,0,1],1)
