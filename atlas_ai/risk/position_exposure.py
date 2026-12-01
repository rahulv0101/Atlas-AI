"""Position-count explanation, not autonomous attribution or new risk policy."""
from atlas_ai.execution.trade_executor import TradeExecutor


def describe(positions, settings):
    result={'scope':'all_positions_on_configured_symbol','symbol':settings.symbol,
        'limit':settings.max_open_trades,'available':positions is not None,
        'total_positions':None,'atlas_managed_positions':None,'manual_or_other_positions':None,
        'policy':'Manual and other positions consume the shared symbol limit. Ownership tags do not prove autonomous entry.'}
    if positions is None:return result
    total=len(positions)
    managed=sum(getattr(p,'magic',None)==settings.magic_number
        and TradeExecutor._is_atlas_comment(getattr(p,'comment','')) for p in positions)
    result.update(total_positions=total,atlas_managed_positions=managed,manual_or_other_positions=total-managed)
    return result
