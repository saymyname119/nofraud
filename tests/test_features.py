from unittest.mock import patch

from app.scoring.model import get_model
from app.scoring.pipeline import score_payment


async def test_scoring_uses_categories_from_shipped_artifact():
    model = get_model()
    with patch.object(model, "score", wraps=model.score) as score:
        await score_payment(
            {"id": "pay_categorical", "amount": 49900, "method": "UPI"},
            {},
        )

    features = score.call_args.args[0]
    assert features.ProductCD == model._model["product_encoder"]["c"]
