def primes_up_to(n: int) -> list[int]:
    out: list[int] = []
    for k in range(2, n + 1):
        is_prime = True
        for d in range(2, k):
            if k % d == 0:
                is_prime = False
                break
        if is_prime:
            out.append(k)
    return out
