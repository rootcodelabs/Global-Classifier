import configparser
import os

# Service endpoints come from constants.ini (shared with Ruuter and the CronManager scripts).
_CONSTANTS_FILE = os.environ.get("CONSTANTS_FILE", "/app/constants.ini")
_config = configparser.ConfigParser(interpolation=None)
_config.optionxform = str
if not _config.read(_CONSTANTS_FILE):
    raise RuntimeError(f"Constants file not found: {_CONSTANTS_FILE}")
_dsl = _config["DSL"]

# Service-to-service calls to Ruuter private internal/ carry the CronManager service key as a header (never in
# the URL). The key comes from constants.ini; never log these headers.
INTERNAL_HEADERS = {
    "Content-Type": "application/json",
    "x-ruuter-service-key": _dsl.get("CRONMANAGER_SERVICE_KEY", ""),
}


# Service-to-service endpoints live under internal/ on Ruuter private
UPDATE_MODEL_TRAINING_STATUS_ENDPOINT = (
    f"{_dsl['GLOBAL_CLASSIFIER_RUUTER_PRIVATE']}/internal/datamodels/training/status/update"
)

CREATE_TRAINING_PROGRESS_SESSION_ENDPOINT = (
    f"{_dsl['GLOBAL_CLASSIFIER_RUUTER_PRIVATE']}/internal/datamodels/progress/create"
)

UPDATE_TRAINING_PROGRESS_SESSION_ENDPOINT = (
    f"{_dsl['GLOBAL_CLASSIFIER_RUUTER_PRIVATE']}/internal/datamodels/progress/update"
)


DEPLOYMENT_ENDPOINT = f"{_dsl['GLOBAL_CLASSIFIER_RUUTER_PRIVATE']}/internal/inference/deploy"

MODEL_TRAINING_SOURCE_PATH = "/app/src/training"  # path in container

TRAINING_LOGS_PATH = "/app/src/training/training_logs.log"

MODEL_RESULTS_PATH = "/app/shared/model_trainer/results"  # stored in the shared folder which is connected to s3-ferry

LOCAL_BASEMODEL_TRAINED_LAYERS_SAVE_PATH = "/app/shared/model_trainer/results/{model_id}/trained_base_model_layers"  # stored in the shared folder which is connected to s3-ferry

LOCAL_CLASSIFICATION_LAYER_SAVE_PATH = "/app/shared/model_trainer/results/{model_id}/classifier_layers"  # stored in the shared folder which is connected to s3-ferry

LOCAL_LABEL_ENCODER_SAVE_PATH = "/app/shared/model_trainer/results/{model_id}/label_encoders"  # stored in the shared folder which is connected to s3-ferry

S3_FERRY_MODEL_STORAGE_PATH = "/models/undeployed"  # folder path in s3 bucket


S3_FERRY_ENDPOINT = f"{_dsl['GLOBAL_CLASSIFIER_S3_FERRY']}/v1/files/copy"
BASE_MODEL_FILENAME = "base_model_trainable_layers_{model_id}"

CLASSIFIER_MODEL_FILENAME = "classifier_{model_id}.pth"


# MODEL TRAINING PROGRESS SESSION CONSTANTS

INITIATING_TRAINING_PROGRESS_STATUS = "Initiating Training"

TRAINING_IN_PROGRESS_PROGRESS_STATUS = "Training In-Progress"

DEPLOYING_MODEL_PROGRESS_STATUS = "Deploying Model"

MODEL_TRAINED_AND_DEPLOYED_PROGRESS_STATUS = "Model Trained And Deployed"

TRAINING_FAILED_STATUS = "Training Failed"

DEPLOYMENT_FAILED_STATUS = "Deployment Failed"


INITIATING_TRAINING_PROGRESS_MESSAGE = "Download and preparing dataset"

TRAINING_IN_PROGRESS_PROGRESS_MESSAGE = (
    "The dataset is being trained on all selected models"
)


DEPLOYING_MODEL_PROGRESS_MESSAGE = (
    "Model training complete. The trained model is now being deployed"
)

MODEL_TRAINED_AND_DEPLOYED_PROGRESS_MESSAGE = (
    "The model was trained and deployed successfully to the environment"
)


TRAINING_FAILED_STATUS_MESSAGE = "Model training has failed"


INITIATING_TRAINING_PROGRESS_PERCENTAGE = 20

TRAINING_IN_PROGRESS_PROGRESS_PERCENTAGE = 30

TRAINING_IN_PROGRESS_PROGRESS_PERCENTAGE_AFTER_DATA_PREPARATION = 40

DEPLOYING_MODEL_PROGRESS_PERCENTAGE = 80

MODEL_TRAINED_AND_DEPLOYED_PROGRESS_PERCENTAGE = 100

TRAINING_FAILED_PROGRESS_PERCENTAGE = 100


# Supported Models for Testing
SUPPORTED_BASE_MODELS = ["estbert", "xlm-roberta", "multilingual-distilbert"]


SUPPORTED_BASE_MODELS = ["estbert", "xlm-roberta", "multilingual-distilbert"]

# Model configurations
MODEL_CONFIGS = {
    "estbert": {
        "model_name": "tartuNLP/EstBERT",
        "tokenizer_name": "tartuNLP/EstBERT",
        "type": "bert",
    },
    "xlm-roberta": {
        "model_name": "xlm-roberta-base",
        "tokenizer_name": "xlm-roberta-base",
        "type": "roberta",
    },
    "multilingual-distilbert": {
        "model_name": "distilbert-base-multilingual-cased",
        "tokenizer_name": "distilbert-base-multilingual-cased",
        "type": "distilbert",
    },
}

SEQUENCE_LENGTH = 128

# OOD Training configurations
SUPPORTED_OOD_METHODS = ["energy", "sngp", "softmax"]

# OOD Default parameters
DEFAULT_OOD_CONFIGS = {
    "energy": {
        "energy_temp": 1.0,
        "energy_margin": 10.0,
        "energy_weight": 0.1,
        "use_energy_loss": True,
    },
    "sngp": {
        "spec_norm_bound": 0.9,
        "gp_hidden_dim": 128,
        "gp_scale": 2.0,
        "gp_bias": 0.0,
        "gp_input_normalization": True,
        "gp_random_feature_type": "orf",
        "gp_cov_momentum": 0.999,
        "gp_cov_ridge_penalty": 1e-3,
    },
    "softmax": {"temperature": 1.0, "use_entropy": True, "calibrate": False},
}
UNCERTAINTY_CONFIGS = {
    "uncertainty_strategy": "sngp",
    "confidence_scaling": False,
    "human_handoff_threshold": 0.8,
}


# Training parameters
DEFAULT_TRAINING_ARGS = {
    "num_train_epochs": 4,
    "per_device_train_batch_size": 8,
    "per_device_eval_batch_size": 8,
    "learning_rate": 2e-5,
    "warmup_steps": 100,
    "weight_decay": 0.01,
    "logging_steps": 50,
    "eval_strategy": "epoch",
    "save_strategy": "epoch",
    "load_best_model_at_end": True,
    "metric_for_best_model": "accuracy",
}


# Data pipeline constants
MIN_SAMPLES_PER_CLASS = 10
TARGET_SAMPLES_FOR_SMALL_DATASETS = 50
TEST_SIZE_RATIO = 0.2

# Model evaluation constants
ACCURACY_WEIGHT = 0.7
F1_WEIGHT = 0.3
