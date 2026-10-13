"""Independent, test-only references. Nothing here imports production physics.

Input floats are converted exactly to high precision: the reference solves the
same admitted initial value problem, rather than a nearby idealised orbit.
"""
from __future__ import annotations

import math
import time


class ReferenceUnavailable(RuntimeError):
    """A reference could not be constructed or trusted; never a passing check."""


def precision_context(dps=80):
    try:
        import mpmath
    except ImportError as exc:
        raise ReferenceUnavailable("mpmath is missing from the validation environment") from exc
    ctx = mpmath.mp.clone()
    ctx.dps = dps
    return ctx


def kepler_state(time_s, initial, mu, *, dps=80):
    """Universal-variable two-body solution, including elliptic/hyperbolic motion.

    A bracketed Newton solve checks its residual, including for many revolutions.
    The returned values retain high precision until the comparison boundary.
    """
    c = precision_context(dps)
    p, v = [c.mpf(x) for x in initial[:3]], [c.mpf(x) for x in initial[3:]]
    t, gm = c.mpf(time_s), c.mpf(mu)
    if gm <= 0:
        raise ValueError("Kepler mu must be positive")
    if t == 0:
        return tuple(p+v)
    if t < 0:
        state = kepler_state(-time_s, (*initial[:3], *(-x for x in initial[3:])), mu, dps=dps)
        return (*state[:3], *(-x for x in state[3:]))
    r0 = c.sqrt(sum(x*x for x in p))
    root_mu = c.sqrt(gm)
    rv = sum(x*y for x, y in zip(p, v))
    alpha = 2/r0-sum(x*x for x in v)/gm

    def stumpff(z):
        if abs(z) < c.mpf("1e-12"):
            cs, ss, tc, ts = c.mpf(".5"), c.mpf(1)/6, c.mpf(".5"), c.mpf(1)/6
            for k in range(1, dps):
                tc *= -z/((2*k+1)*(2*k+2))
                ts *= -z/((2*k+2)*(2*k+3))
                cs += tc
                ss += ts
                if max(abs(tc), abs(ts)) < c.eps:
                    break
            return cs, ss
        root = c.sqrt(abs(z))
        if z > 0:
            return (1-c.cos(root))/z, (root-c.sin(root))/root**3
        return (c.cosh(root)-1)/(-z), (c.sinh(root)-root)/root**3

    def equation(x):
        cs, ss = stumpff(alpha*x*x)
        f = rv/root_mu*x*x*cs+(1-alpha*r0)*x**3*ss+r0*x-root_mu*t
        derivative = rv/root_mu*x*(1-alpha*x*x*ss)+(1-alpha*r0)*x*x*cs+r0
        return f, derivative, cs, ss

    lo = c.mpf(0)
    if alpha > 0:
        guess = root_mu*alpha*t
    elif alpha < 0:
        denom = rv+c.sqrt(-gm/alpha)*(1-r0*alpha)
        argument = -2*gm*alpha*t/denom if denom else 0
        guess = c.sqrt(-1/alpha)*c.log(argument) if argument > 1 else root_mu*t/r0
    else:
        guess = root_mu*t/r0
    hi = max(c.mpf(1), guess)
    for _ in range(256):
        if equation(hi)[0] >= 0:
            break
        hi *= 2
    else:
        raise ReferenceUnavailable("Universal Kepler root could not be bracketed")
    x = min(max(guess, lo), hi)
    tolerance = c.power(10, -dps+15)*max(root_mu*t, 1)
    for _ in range(512):
        residual, derivative, cs, ss = equation(x)
        if abs(residual) <= tolerance:
            break
        if residual > 0:
            hi = x
        else:
            lo = x
        candidate = x-residual/derivative
        x = candidate if lo < candidate < hi else (lo+hi)/2
    else:
        raise ReferenceUnavailable("Universal Kepler root did not satisfy the residual bound")
    f = 1-x*x*cs/r0
    g = t-x**3*ss/root_mu
    position = [f*a+g*b for a, b in zip(p, v)]
    radius = c.sqrt(sum(a*a for a in position))
    fd = root_mu/(radius*r0)*(alpha*x**3*ss-x)
    gd = 1-x*x*cs/radius
    return tuple(position+[fd*a+gd*b for a, b in zip(p, v)])


def ballistic_state(time_s, initial, *, dps=80):
    c = precision_context(dps)
    t = c.mpf(time_s)
    p, v = [c.mpf(x) for x in initial[:3]], [c.mpf(x) for x in initial[3:]]
    return tuple([a+t*b for a, b in zip(p, v)]+v)


def propulsion_state(time_s, initial, *, dry_kg=850., fuel_kg=100.,
                     thrust_n=100., isp_s=300., start_s=0., duration_s=120.,
                     impulses=(), dps=80):
    """Force-free constant inertial thrust or ordered inertial impulses.

    Integrates the variable-mass rocket equation analytically, including coast
    after the declared burn end or fuel exhaustion. Impulses are right-sided.
    """
    c = precision_context(dps)
    t = c.mpf(time_s)
    state = list(ballistic_state(time_s, initial, dps=dps))
    dry, fuel, exhaust = c.mpf(dry_kg), c.mpf(fuel_kg), c.mpf(isp_s)*c.mpf(9.80665)
    if impulses:
        for at, dv, direction in impulses:
            if t < c.mpf(at):
                break
            dv = c.mpf(dv)
            needed = (dry+fuel)*(1-c.exp(-dv/exhaust))
            if needed > fuel:
                dv = exhaust*c.log((dry+fuel)/dry)
                needed = fuel
            fuel -= needed
            length = c.sqrt(sum(c.mpf(x)**2 for x in direction))
            for j in range(3):
                delta = dv*c.mpf(direction[j])/length
                state[j] += delta*(t-c.mpf(at))
                state[j+3] += delta
        return tuple(state), fuel
    thrust = c.mpf(thrust_n)
    if thrust <= 0 or t <= start_s:
        return tuple(state), fuel
    flow = thrust/exhaust
    elapsed = min(max(t-c.mpf(start_s), 0), c.mpf(duration_s), fuel/flow)
    mass0 = dry+fuel
    mass = mass0-flow*elapsed
    logarithm = c.log(mass0/mass)
    delta_v = exhaust*logarithm
    displacement = exhaust*(elapsed-mass/flow*logarithm)
    state[0] += displacement+delta_v*max(t-c.mpf(start_s)-elapsed, 0)
    state[3] += delta_v
    return tuple(state), fuel-flow*elapsed


def state_errors(actual, expected, *, origin=None):
    """Use high precision for subtraction before rounding reported errors."""
    c = precision_context()
    reference = [c.mpf(x) for x in expected]
    delta = [c.mpf(a if hasattr(a, "_mpf_") else float(a))-b for a, b in zip(actual, reference)]
    orientation = reference if origin is None else [x-c.mpf(y) for x, y in zip(reference, origin)]
    pnorm = c.sqrt(sum(x*x for x in orientation[:3]))
    velocity = orientation[3:]
    radial = [x/pnorm for x in orientation[:3]] if pnorm else [c.mpf(0)]*3
    h = [orientation[1]*velocity[2]-orientation[2]*velocity[1],
         orientation[2]*velocity[0]-orientation[0]*velocity[2],
         orientation[0]*velocity[1]-orientation[1]*velocity[0]]
    hn = c.sqrt(sum(x*x for x in h))
    normal = [x/hn for x in h] if hn else [c.mpf(0)]*3
    along = [normal[1]*radial[2]-normal[2]*radial[1],
             normal[2]*radial[0]-normal[0]*radial[2],
             normal[0]*radial[1]-normal[1]*radial[0]]
    r_error = sum(a*b for a, b in zip(delta[:3], radial))
    t_error = sum(a*b for a, b in zip(delta[:3], along))
    result = {"position_error_m": float(c.sqrt(sum(x*x for x in delta[:3]))),
              "velocity_error_m_s": float(c.sqrt(sum(x*x for x in delta[3:]))),
              "radial_error_m": float(r_error), "along_track_error_m": float(t_error),
              "normal_error_m": float(sum(a*b for a, b in zip(delta[:3], normal)))}
    result["phase_error_rad"] = float(c.atan2(t_error, pnorm+r_error)) if hn else None
    return result


def accuracy_verdict(peak, budget, *, oracle, reference_gap=None, evaluated=True):
    """No budget or no reference can ever produce an accuracy pass."""
    if not evaluated:
        return {"status": "not_evaluated", "oracle": oracle}
    if not oracle:
        return {"status": "inconclusive", "oracle": None, "reason": "No independent reference"}
    # Phase is undefined for radial/zero-angular-momentum states. It is an
    # optional diagnostic, not a nonfinite position/velocity error.
    if any(not math.isfinite(float(value)) for value in peak.values() if value is not None):
        return {"status": "failed", "oracle": oracle, "reason": "Nonfinite measured error"}
    if reference_gap and any(not math.isfinite(float(value)) for value in reference_gap.values() if value is not None):
        return {"status": "inconclusive", "oracle": oracle, "reason": "Nonfinite reference precision gap"}
    keys = {"position_max_m": "position_error_m", "velocity_max_m_s": "velocity_error_m_s",
            "fuel_max_kg": "fuel_error_kg"}
    if budget:
        unknown = set(budget)-set(keys)
        if unknown:
            raise ValueError("Unknown accuracy budget fields: "+", ".join(sorted(unknown)))
        if any(not math.isfinite(float(v)) or float(v) <= 0 for v in budget.values()):
            raise ValueError("Accuracy budgets must be finite and positive")
    if reference_gap:
        for bound, metric in keys.items():
            if metric not in reference_gap:
                continue
            limit = (budget or {}).get(bound)
            # Without an engineering bound, reference uncertainty must be a
            # small fraction of observed error, or below a FP64 reporting floor.
            threshold = limit/10 if limit else max(peak.get(metric, 0)/10,
                1e-9 if metric == "position_error_m" else 1e-12)
            if reference_gap[metric] > threshold:
                return {"status": "inconclusive", "oracle": oracle,
                        "reason": "Reference precision gap can change the conclusion",
                        "reference_gap": reference_gap}
    if not budget:
        return {"status": "measured", "oracle": oracle, "reference_gap": reference_gap}
    missing = [keys[k] for k in budget if keys[k] not in peak]
    if missing:
        return {"status": "inconclusive", "oracle": oracle, "reason": "Budget metrics were not checked: "+str(missing)}
    failed = [key for key, value in budget.items()
              if not math.isfinite(peak[keys[key]]) or peak[keys[key]] > value]
    return {"status": "failed" if failed else "passed", "oracle": oracle,
            "budget": budget, "failed_metrics": failed, "reference_gap": reference_gap}


def conservation_errors(actual, initial, mu):
    """First integrals for the isolated, massless, inertial two-body case only."""
    c = precision_context()
    gm = c.mpf(mu)
    def invariants(state):
        p, v = [c.mpf(float(x)) for x in state[:3]], [c.mpf(float(x)) for x in state[3:]]
        radius = c.sqrt(sum(x*x for x in p))
        energy = sum(x*x for x in v)/2-gm/radius
        angular = [p[1]*v[2]-p[2]*v[1], p[2]*v[0]-p[0]*v[2], p[0]*v[1]-p[1]*v[0]]
        return energy, angular
    energy, angular = invariants(actual)
    initial_energy, initial_angular = invariants(initial)
    if not initial_energy or not any(initial_angular):
        raise ReferenceUnavailable("Relative first integrals are undefined for this initial state")
    return {"energy_relative_error_abs": float(abs((energy-initial_energy)/initial_energy)),
            "angular_momentum_relative_error_abs": float(c.sqrt(sum((a-b)**2 for a, b in zip(angular, initial_angular))
                                                               /sum(x*x for x in initial_angular)))}


class TaylorRailReference:
    """Independent arbitrary-precision ODE for a prescribed linear Rail field.

    ``frames`` supplies raw admitted knot coordinates, not production Rail
    interpolation or force functions. Parameters are reset at every knot.
    """
    def __init__(self, initial, frames, masses, dt, gravity, bits, deadline):
        try:
            import heyoka as hy
        except ImportError as exc:
            raise ReferenceUnavailable("heyoka is missing; Taylor reference was not evaluated") from exc
        if not hasattr(hy, "real"):
            raise ReferenceUnavailable("heyoka was built without arbitrary precision support")
        self.hy, self.bits, self.frames = hy, bits, frames
        self.dt, self.masses, self.deadline = dt, masses, deadline
        self.index = 0
        self.last_time = 0.
        # This child process owns its NumPy allocator; avoid leaking hy.real
        # array elements during a long reference trajectory.
        hy.install_custom_numpy_mem_handler()
        x, y, z, vx, vy, vz = hy.make_vars("x", "y", "z", "vx", "vy", "vz")
        accel = [0., 0., 0.]
        anchor = 7*len(masses)
        for i in range(len(masses)):
            base = i*7
            delta = [q-(hy.par[base+j]+hy.par[base+3+j]*(hy.time-hy.par[anchor]))
                     for j, q in enumerate((x, y, z))]
            square = sum(q*q for q in delta)
            for j in range(3):
                accel[j] = accel[j]-hy.par[base+6]*delta[j]/(square*hy.sqrt(square))
        self.gravity = gravity
        self.check_deadline()
        self.integrator = hy.taylor_adaptive(
            [(x, vx), (y, vy), (z, vz), (vx, accel[0]), (vy, accel[1]), (vz, accel[2])],
            [self.real(q) for q in initial], pars=self.parameters(0),
            fp_type=hy.real, prec=bits, high_accuracy=True, compact_mode=True)
        self.check_deadline()

    def real(self, value):
        return self.hy.real(value, prec=self.bits)

    def check_deadline(self):
        if time.monotonic() >= self.deadline:
            raise TimeoutError("Taylor reference deadline reached")

    def parameters(self, index):
        first, second = self.frames(index), self.frames(index+1)
        values = []
        for i, mass in enumerate(self.masses):
            a, b = [self.real(x) for x in first[i][:3]], [self.real(x) for x in second[i][:3]]
            values.extend(a)
            values.extend((q-p)/self.real(self.dt) for p, q in zip(a, b))
            values.append(self.real(float(self.gravity*mass)))
        values.append(self.real(index*self.dt))
        return values

    def at(self, target):
        if target < self.last_time:
            raise ValueError("Taylor reference queries must be monotonic")
        while self.last_time < target:
            self.check_deadline()
            boundary = min(target, (self.index+1)*self.dt)
            outcome = self.integrator.propagate_until(self.real(boundary))
            if outcome[0] != self.hy.taylor_outcome.time_limit:
                raise ReferenceUnavailable(f"Taylor reference failed to reach {boundary}: {outcome[0]}")
            self.last_time = boundary
            if self.last_time == (self.index+1)*self.dt:
                self.index += 1
                self.integrator.pars[:] = self.parameters(self.index)
        c = precision_context()
        return tuple(c.mpf(str(q)) for q in self.integrator.state)
