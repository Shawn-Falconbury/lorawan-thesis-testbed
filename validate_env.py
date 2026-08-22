#!/usr/bin/env python3
"""Pre-freeze validation for thesis-env.
Checks the three detection algorithms AND the pandas operations the device-window
feature pipeline depends on (DEC-006 sparse->dense join, DEC-009 forward-fill).
pandas 3.0 made copy-on-write the default and removed deprecated APIs, so the
join/ffill path is the real risk, not the estimators."""
import sys, platform, warnings
import numpy as np, pandas as pd

FAIL=[]
def check(name, fn):
    try:
        fn(); print("  PASS  %s"%name)
    except Exception as e:
        print("  FAIL  %s -> %r"%(name,e)); FAIL.append(name)

print("python     ", platform.python_version())
print("platform   ", platform.platform())
print("numpy      ", np.__version__)
print("pandas     ", pd.__version__)

rng=np.random.default_rng(42)
X=rng.normal(size=(400,8))

def t_iforest():
    from sklearn.ensemble import IsolationForest
    m=IsolationForest(n_estimators=100,contamination=0.05,random_state=0).fit(X)
    assert m.predict(X).shape==(400,)

def t_ocsvm():
    from sklearn.svm import OneClassSVM
    from sklearn.preprocessing import StandardScaler
    Z=StandardScaler().fit_transform(X)
    m=OneClassSVM(kernel="rbf",nu=0.05,gamma="auto").fit(Z)
    assert m.predict(Z).shape==(400,)

def t_autoencoder():
    import os; os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL","3")
    import tensorflow as tf
    from tensorflow import keras
    ae=keras.Sequential([keras.layers.Input(shape=(8,)),
                         keras.layers.Dense(4,activation="relu"),
                         keras.layers.Dense(8,activation="sigmoid")])
    ae.compile(optimizer="adam",loss="mse")
    ae.fit(X,X,epochs=2,batch_size=32,verbose=0)
    assert ae.predict(X,verbose=0).shape==(400,8)

def t_metrics():
    from sklearn.metrics import f1_score, confusion_matrix, roc_auc_score
    y=rng.integers(0,2,400); p=rng.integers(0,2,400)
    f1_score(y,p); confusion_matrix(y,p); roc_auc_score(y,rng.random(400))

def t_merge_asof():
    """DEC-006: join the SPARSE adr_control stream onto the DENSE uplink stream."""
    up=pd.DataFrame({"ts":pd.date_range("2026-08-21",periods=200,freq="30s"),
                     "dev_eui":"aa","dr":0})
    adr=pd.DataFrame({"ts":pd.to_datetime(["2026-08-21 00:00:30","2026-08-21 00:01:00"]),
                      "dev_eui":"aa","status":[5,5],"commanded_dr":[3,3]})
    j=pd.merge_asof(up.sort_values("ts"),adr.sort_values("ts"),on="ts",by="dev_eui",
                    direction="backward")
    assert len(j)==200
    assert j["status"].notna().sum()==199, j["status"].notna().sum()

def t_ffill_state():
    """DEC-009: carry last-known ADR state forward across windows after backoff."""
    df=pd.DataFrame({"status":[np.nan,5.0,np.nan,np.nan,np.nan],
                     "commanded_dr":[np.nan,3.0,np.nan,np.nan,np.nan],
                     "dr":[0,0,0,0,0]})
    df["last_status"]=df["status"].ffill()
    df["last_cmd_dr"]=df["commanded_dr"].ffill()
    df["dr_gap"]=df["last_cmd_dr"]-df["dr"]
    assert df["last_status"].iloc[-1]==5.0
    assert df["dr_gap"].iloc[-1]==3.0

def t_groupby_window():
    df=pd.DataFrame({"dev_eui":["a"]*100+["b"]*100,
                     "ts":list(pd.date_range("2026-08-21",periods=100,freq="30s"))*2,
                     "v":rng.normal(size=200)})
    g=df.set_index("ts").groupby("dev_eui").resample("15min")["v"].agg(["count","mean","std"])
    assert len(g)>0

def t_copy_on_write():
    """pandas 3.0 CoW: chained assignment silently no-ops. Catch it now, not in results."""
    df=pd.DataFrame({"a":[1,2,3]})
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        df.loc[:, "a"] = df["a"] * 2          # correct form must not warn
    assert df["a"].tolist()==[2,4,6]

for n,f in [("IsolationForest",t_iforest),("OneClassSVM",t_ocsvm),
            ("Autoencoder (TF/Keras)",t_autoencoder),("metrics",t_metrics),
            ("merge_asof sparse->dense (DEC-006)",t_merge_asof),
            ("ffill carried ADR state (DEC-009)",t_ffill_state),
            ("groupby+resample windows",t_groupby_window),
            ("pandas 3.0 copy-on-write",t_copy_on_write)]:
    check(n,f)

print("\nRESULT:", "ALL PASS" if not FAIL else "FAILURES: %s"%FAIL)
sys.exit(1 if FAIL else 0)
