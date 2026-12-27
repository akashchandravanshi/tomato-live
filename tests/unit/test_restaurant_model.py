"""Metadata tests for restaurant database constraints."""

from sqlalchemy import CheckConstraint

from app.models.restaurant import Restaurant


def test_restaurant_coordinates_have_named_range_constraints() -> None:
    checks = {
        constraint.name: str(constraint.sqltext)
        for constraint in Restaurant.__table__.constraints
        if isinstance(constraint, CheckConstraint)
    }

    assert checks["ck_restaurants_latitude_range"] == "latitude BETWEEN -90 AND 90"
    assert (
        checks["ck_restaurants_longitude_range"]
        == "longitude BETWEEN -180 AND 180"
    )
