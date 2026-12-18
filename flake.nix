{
  description = "sculta-bench — Independent external oracles and Gate benchmark suites";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixpkgs-unstable";
  };

  outputs = { self, nixpkgs }:
    let
      systems = [ "aarch64-darwin" "x86_64-darwin" "x86_64-linux" "aarch64-linux" ];
      forAllSystems = f: nixpkgs.lib.genAttrs systems (system: f system nixpkgs.legacyPackages.${system});
    in
    {
      devShells = forAllSystems (system: pkgs: {
        default = pkgs.mkShell {
          name = "sculta-bench-dev";

          packages = with pkgs; [
            python313
            uv
            poppler-utils
            hyperfine
            jq
            git
            ripgrep
          ];

          shellHook = ''
            export UV_PYTHON="${pkgs.python313}/bin/python3"
            export UV_PYTHON_DOWNLOADS=never
          '';
        };
      });
    };
}
