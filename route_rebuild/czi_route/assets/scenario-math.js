"use strict";
(function (scope) {
    function coefficientValue(a, b, kA, kB) {
        if (![a, b, kA, kB].every(x => Number.isFinite(x) && x >= 0)) {
            throw new RangeError("Требуются конечные неотрицательные числа.");
        }
        const N_A = a * kA;
        const N_B = b * kB;
        const delta = N_A - N_B;
        const ratio = N_B === 0 ? null : N_A / N_B;
        if (![N_A, N_B, delta].every(Number.isFinite) || (ratio !== null && !Number.isFinite(ratio))) {
            throw new RangeError("Число вышло за допустимый диапазон.");
        }
        return {N_A, N_B, delta, ratio};
    }
    scope.compassScenarioMath = {coefficientValue};
    if (typeof module !== "undefined") module.exports = scope.compassScenarioMath;
})(globalThis);
