// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;
/// Never deployed. The code runs only inside a read-only node call (contract creation that is thrown away): it buys a token,
/// sells everything and hands back what happened.
contract TradeProbe {
    constructor(address router, address weth, address token, address pool, address mid, uint256 share) payable {
        uint256[8] memory r; // buy ok, tokens received, tokens that left the pool, sell ok, native back, tokens that arrived in the pool, step, native in
        r[7] = msg.value;
        bool ok; bytes memory d;
        (ok, ) = weth.call{value: msg.value}(abi.encodeWithSignature("deposit()"));
        if (ok) (ok, ) = weth.call(abi.encodeWithSignature("approve(address,uint256)", router, type(uint256).max));
        r[6] = ok ? 1 : 0;
        if (ok) {
            uint256 p0 = bal(token, pool);
            (ok, d) = router.call(sw(weth, mid, token, msg.value));
            r[1] = bal(token, address(this));
            r[2] = p0 - bal(token, pool);
            r[0] = ok ? 1 : 0;
            if (ok && r[1] > 0) {
                r[6] = 2;
                (ok, d) = token.call(abi.encodeWithSignature("approve(address,uint256)", router, type(uint256).max));
                p0 = bal(token, pool);
                (ok, d) = router.call(sw(token, mid, weth, r[1] * share / 10000));
                r[3] = ok ? 1 : 0;
                r[4] = bal(weth, address(this));
                r[5] = bal(token, pool) - p0;
            }
        }
        if (d.length > 400) d = "";
        bytes memory out = abi.encode(r, d);
        assembly { return(add(out, 32), mload(out)) }
    }
    function sw(address a, address mid, address b, uint256 n) private view returns (bytes memory) {
        address[] memory path = new address[](mid == address(0) ? 2 : 3); path[0] = a; path[1] = mid; path[path.length - 1] = b;
        return abi.encodeWithSignature("swapExactTokensForTokensSupportingFeeOnTransferTokens(uint256,uint256,address[],address,uint256)", n, 0, path, address(this), type(uint256).max);
    }
    function bal(address t, address a) private view returns (uint256 v) {
        (bool ok, bytes memory d) = t.staticcall(abi.encodeWithSignature("balanceOf(address)", a));
        if (ok && d.length >= 32) v = abi.decode(d, (uint256));
    }
}
