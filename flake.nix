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
      devShells = forAllSystems (system: pkgs:
        let
          pythonEnv = pkgs.python313.withPackages (ps: [ ps.ezdxf ]);
        in
        {
          default = pkgs.mkShell {
            name = "sculta-bench-dev";

            packages = with pkgs; [
              pythonEnv
              uv
              poppler-utils
              hyperfine
              jq
              git
              ripgrep

              # Gate 2 external oracle & baseline tools
              resvg
              d2
              graphviz
            ];

            shellHook = ''
              export UV_PYTHON="${pythonEnv}/bin/python3"
              export UV_PYTHON_DOWNLOADS=never
            '';
          };
        });
    };
}
