"""Downloads the ASHRAE building metadata file from the Kaggle competition "ashrae-energy-prediction".

Usage:   python load_data.py   (asks for Kaggle credentials via kagglehub.login())
Output:  building_metadata.csv in the current working directory
"""
import kagglehub
import pandas as pd


def load_data() -> pd.DataFrame:
    """Downloads building_metadata.csv from Kaggle, saves a local copy and returns it as a DataFrame."""

    filename = "building_metadata.csv"
    path = kagglehub.competition_download('ashrae-energy-prediction', path=filename)   # path to the downloaded file

    df = pd.read_csv(path)
    df.to_csv(filename)            # note: without index=False -> the saved file gets an extra index column

    return df

kagglehub.login()                  # interactive Kaggle login (required to access competition data)
load_data()
