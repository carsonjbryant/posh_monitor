# ── Bayesian Blocks (Vanderplas 2012, adapted from Jake Vanderplas' reference) ──

import math


def bayesian_blocks(t):
    """Bayesian Blocks Implementation

    By Jake Vanderplas.  License: BSD
    Based on algorithm outlined in http://adsabs.harvard.edu/abs/2012arXiv1207.5578S

    Parameters
    ----------
    t : array-like
        data to be histogrammed

    Returns
    -------
    edges : ndarray
        array containing the (N+1) bin edges
    """
    t = sorted(t)
    N = len(t)
    if N < 2:
        return []  # Need at least 2 points to define a bin

    # ncp_prior ("number of change points prior") is the penalty subtracted from
    # each candidate partition's fitness score. It controls the tradeoff between
    # fit quality and model complexity: higher values produce fewer, broader blocks
    # while lower values allow more change points. log(N) is the standard heuristic
    # — it scales gently with data size, avoiding over-segmentation on small inputs.
    # Values in the range 4–6 are reasonable for manually tuned behaviour.
    ncp_prior = math.log(N)  

    # create length-(N + 1) array of cell edges
    edges = [t[0]] + [0.5 * (t[i + 1] + t[i]) for i in range(N - 1)] + [t[-1]]
    block_length = [t[-1] - e for e in edges]

    # arrays needed for the iteration
    best = [0.0] * N
    last = [0] * N
    log = math.log

    #-----------------------------------------------------------------
    # Start with first data cell; add one cell at each iteration
    #-----------------------------------------------------------------
    # NOTE: the reference implementation carries an all-ones count vector
    # (nn_vec) and rebuilds the counts with slice sums on every iteration,
    # which makes the whole DP O(N^3) — tens of seconds on ~3k listings.
    # The weights here are constant 1, so the number of points in cells
    # [i..K] is exactly K+1-i; using that closed form and fusing the
    # per-K passes into a single loop brings it to O(N^2) (<1s at current
    # data sizes). Arithmetic order is unchanged, so output is
    # bit-identical to the slice-sum version.
    for K in range(N):
        bk1 = block_length[K + 1]
        fit_vec = [0.0] * (K + 1)
        for i in range(K + 1):
            c = K + 1 - i                # points in cells [i..K] (all weights 1)
            w = block_length[i] - bk1    # width of the candidate block
            if w < 1e-10:
                w = 1e-10
            v = c * (log(c) - log(w))
            if i:
                v += best[i - 1]         # add cumulative best up to i-1
            fit_vec[i] = v - ncp_prior
        i_max = max(range(K + 1), key=fit_vec.__getitem__)
        last[K] = i_max
        best[K] = fit_vec[i_max]

    #-----------------------------------------------------------------
    # Recover changepoints by iteratively peeling off the last block
    #-----------------------------------------------------------------
    change_points = [0] * N
    i_cp = N
    ind = N
    while True:
        i_cp -= 1
        change_points[i_cp] = ind
        if ind == 0:
            break
        ind = last[ind - 1]
    change_points = change_points[i_cp:]

    return [edges[cp] for cp in change_points]


def bayesian_blocks_log_transform(prices, min_width=3.0):
    """Bayesian Blocks on log-transformed prices, with a minimum bin width.

    Works in two stages:
      1. Run bayesian_blocks on log(price) so the algorithm sees a roughly
         uniform distribution — suppressing the over-segmentation caused by
         dense clusters of round-number prices in the lower range while
         preserving sensitivity in the sparse high-price tail.
      2. Exponentiate edges back to price-space, then merge any adjacent
         edges closer than min_width to remove pathologically narrow bins.

    Parameters
    ----------
    prices    : list of positive floats (raw prices, already filtered > 0)
    min_width : minimum allowed bin width in price-space (default $3)

    Returns
    -------
    edges : list of floats — bin edges in price-space, including both endpoints

    """
    if not prices:
        return []

    log_prices = [math.log(p) for p in prices]
    log_edges = bayesian_blocks(log_prices)

    if not log_edges:
        return []

    # Map edges back to price-space
    price_edges = [math.exp(e) for e in log_edges]

    # Merge bins narrower than min_width, preserving first and final edges
    merged = [price_edges[0]]
    for e in price_edges[1:]:
        if e - merged[-1] >= min_width:
            merged.append(e)
    # If the last edge was merged away (too close to previous), preserve it
    if merged[-1] != price_edges[-1]:
        merged.append(price_edges[-1])

    return [round(e, 2) for e in merged]
