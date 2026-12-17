"""horizon-zf1: the zero-fee premise study on Lighter's public trade archive (lock draft 12).

Stage A holds the guarded readers, the return-free checks C1 to C4, C6, C7 and C9, and the spread record of check C11.
`lock.py` holds the constants that `estimate.py` uses, and re-exports the floor, the cap and the line of rule 4 from
`spread.py`. `estimate.py` holds the estimator, the data clauses, the verdict and the view helpers of rules 7 to 10 on
arrays. No module yet reads a price from the trade archive or joins a fee class to a price: that is the accumulator of a
later part.
"""
