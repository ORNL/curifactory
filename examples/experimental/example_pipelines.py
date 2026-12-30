from sklearn.datasets import load_iris
from sklearn.ensemble import RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import train_test_split

import curifactory.experimental as cf
from curifactory.experimental.caching import PickleCacher
from curifactory.experimental.reporting import JsonReporter


@cf.stage(
    cf.Artifact("training_data", PickleCacher()),
    cf.Artifact("testing_data", PickleCacher()),
)
def load_data(test_percent: float, seed: int):
    data = load_iris()

    x_train, x_test, y_train, y_test = train_test_split(
        data.data, data.target, test_size=test_percent, random_state=seed
    )

    return (x_train, y_train), (x_test, y_test)


@cf.stage(cf.Artifact("model", PickleCacher()))
def train_model(
    training_data: tuple,
    clf_type: type,
    seed: int,
    balanced: bool,
    forest_n: int = None,
):
    weight = "balanced" if balanced else None
    model_args = dict(class_weight=weight, random_state=seed)

    # set up model-specific from parameters
    if isinstance(clf_type, RandomForestClassifier):
        model_args.update(dict(n_estimators=forest_n))

    # fit the parameterized model
    clf = clf_type(**model_args).fit(training_data[0], training_data[1])
    return clf


@cf.stage(cf.Artifact("scores"))
def test_models(models: list, model_names: list[str], testing_data):
    scores = {}

    for i, model in enumerate(models):
        score = model.score(testing_data[0], testing_data[1])
        scores[model_names[i]] = score

    print(scores)
    cf.report(JsonReporter(scores))
    return scores


@cf.pipeline
def model_training(
    clf_type: type = LogisticRegression,
    test_percent: float = 0.25,
    seed: int = 42,
    balanced: bool = False,
    forest_n: int = 100,
):
    train_data, test_data = load_data(test_percent, seed)
    model = train_model(train_data, clf_type, seed, balanced, forest_n)
    return model


@cf.pipeline
def compare_models(model_pipes: list[model_training]):
    test_data = model_pipes[0].artifacts.testing_data[0]
    names = [pipe.name for pipe in model_pipes]
    models = cf.ArtifactList(
        "models", [pipe.artifacts.model[0] for pipe in model_pipes]
    )
    scores = test_models(models, names, test_data)
    return scores


lr = model_training("simple_lr", balanced=True, clf_type=LogisticRegression, seed=1)
rf = model_training("simple_rf", clf_type=RandomForestClassifier, seed=1)

comapre_lr_rf = compare_models("compare_lr_rf", model_pipes=[lr, rf])
