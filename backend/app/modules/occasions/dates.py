from datetime import date


def occurrence(target, rule, today):
    if rule == "once" or target >= today:
        return target
    for year in range(today.year, today.year + 9):
        try:
            day = target.replace(year=year)
        except ValueError:
            if rule == "leap_only":
                continue
            day = date(year, 2, 28)
        if day >= today:
            return day
    raise ValueError("No valid date")
