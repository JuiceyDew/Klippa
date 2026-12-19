{
  description = "Klipper + Moonraker + Mainsail as a web UI, restyled, with a setup hub and USB camera view";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

  outputs = { self, nixpkgs }:
    let
      systems = [ "x86_64-linux" "aarch64-linux" ];
      forAll = f: nixpkgs.lib.genAttrs systems (system: f nixpkgs.legacyPackages.${system});
    in
    {
      packages = forAll (pkgs: import ./nix/package.nix { inherit pkgs; src = self; });

      apps = forAll (pkgs: {
        default = {
          type = "app";
          program = nixpkgs.lib.getExe self.packages.${pkgs.stdenv.hostPlatform.system}.launcher;
        };
      });

      nixosModules.default = import ./nix/module.nix self;
      nixosModules.klipper-webui = self.nixosModules.default;

      devShells = forAll (pkgs: {
        default = pkgs.mkShell {
          packages = [ (pkgs.python3.withPackages (p: [ p.tornado p.pytest ])) pkgs.shellcheck ];
        };
      });

      checks = forAll (pkgs:
        let
          system = pkgs.stdenv.hostPlatform.system;
          py = pkgs.python3.withPackages (p: [ p.tornado p.pytest ]);
        in
        {
          hub-tests = pkgs.runCommand "klipper-webui-hub-tests" { } ''
            cp -r ${self}/hub ${self}/configs .
            chmod -R u+w .
            ${py}/bin/python -m pytest -q -p no:cacheprovider hub/tests
            touch $out
          '';
          install-sh = pkgs.runCommand "klipper-webui-shellcheck" { } ''
            ${pkgs.shellcheck}/bin/shellcheck ${self}/install.sh
            touch $out
          '';
          inherit (self.packages.${system}) hub launcher mainsail;
        } // nixpkgs.lib.optionalAttrs (system == "x86_64-linux") {
          vm = pkgs.testers.runNixOSTest (import ./nix/test.nix self);
        });

      formatter = forAll (pkgs: pkgs.nixpkgs-fmt);
    };
}
